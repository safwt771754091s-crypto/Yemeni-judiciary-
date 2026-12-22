"""Private Cloudflare R2 object storage for original judiciary case documents.

The bucket stays private. Callers receive only short-lived, signed download URLs
after the API has checked the case access scope.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import uuid
from urllib.parse import quote

import httpx

from app.core.config import settings


def _client():
    if not all(
        (
            settings.judiciary_r2_access_key_id,
            settings.judiciary_r2_secret_access_key,
            settings.judiciary_r2_endpoint,
        )
    ):
        raise RuntimeError("JUDICIARY_R2 credentials or endpoint are not configured")

    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:  # pragma: no cover - deployment dependency guard
        raise RuntimeError("boto3 is required for Cloudflare R2 storage") from exc

    return boto3.client(
        "s3",
        endpoint_url=settings.judiciary_r2_endpoint,
        aws_access_key_id=settings.judiciary_r2_access_key_id,
        aws_secret_access_key=settings.judiciary_r2_secret_access_key,
        aws_session_token=settings.judiciary_r2_session_token,
        region_name=settings.judiciary_r2_region,
        config=Config(
            signature_version="s3v4",
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )


def upload_case_document(
    *,
    case_id: str,
    user_id: str,
    filename: str,
    content_type: str | None,
    payload: bytes,
) -> dict[str, str | int]:
    """Upload an original file and return its private object reference."""
    if not payload:
        raise ValueError("Cannot store an empty case document")
    case_uuid = uuid.UUID(str(case_id))
    user_uuid = str(user_id)
    safe_name = re.sub(r"[^\w. -]", "_", filename).strip(" .")[:180] or "document"
    digest = hashlib.sha256(payload).hexdigest()
    key = f"cases/{case_uuid}/evidence/{uuid.uuid4().hex}/{safe_name}"
    worker = _intake_worker_base()
    if worker:
        response = httpx.put(
            f"{worker}/r2/case-document",
            headers={
                **_intake_worker_headers(),
                "X-Case-Id": str(case_uuid),
                "X-Intake-User": user_uuid[:128],
                "X-Case-Filename": safe_name,
                "X-File-Sha256": digest,
                "Content-Type": content_type or "application/octet-stream",
            },
            content=payload,
            timeout=httpx.Timeout(60.0, connect=10.0),
        )
        response.raise_for_status()
        key = response.json()["key"]
    else:
        _client().put_object(
            Bucket=settings.judiciary_r2_bucket,
            Key=key,
            Body=payload,
            ContentLength=len(payload),
            ContentType=content_type or "application/octet-stream",
            Metadata={"case-id": str(case_uuid), "uploaded-by": user_uuid[:128], "sha256": digest},
        )
    return {"key": key, "sha256": digest, "size": len(payload)}


def delete_case_document(*, object_key: str) -> None:
    """Best-effort cleanup for an object that failed to attach to its evidence row."""
    if not object_key.startswith("cases/") or ".." in object_key.split("/"):
        raise ValueError("Invalid judiciary object key")
    worker = _intake_worker_base()
    if worker:
        response = httpx.post(
            f"{worker}/r2/delete-case-document",
            headers=_intake_worker_headers(),
            json={"object_key": object_key},
            timeout=httpx.Timeout(20.0, connect=5.0),
        )
        response.raise_for_status()
        return
    _client().delete_object(Bucket=settings.judiciary_r2_bucket, Key=object_key)


def create_case_document_download_url(
    *, object_key: str, filename: str, expires_seconds: int | None = None
) -> str:
    """Create a short-lived URL; callers must authorize the case before calling."""
    if not object_key.startswith("cases/") or ".." in object_key.split("/"):
        raise ValueError("Invalid judiciary object key")
    ttl = expires_seconds or settings.judiciary_r2_presign_ttl_seconds
    ttl = max(60, min(int(ttl), 900))
    disposition = "attachment; filename*=UTF-8''" + quote(filename, safe="")
    worker = _intake_worker_base()
    if worker:
        claims = {"key": object_key, "filename": filename[:240], "exp": int(time.time()) + ttl}
        encoded = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).decode().rstrip("=")
        signature = hmac.new((settings.intake_queue_token or "").encode(), encoded.encode(), hashlib.sha256).digest()
        signed = encoded + "." + base64.urlsafe_b64encode(signature).decode().rstrip("=")
        return f"{worker}/download?token={signed}"
    return _client().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.judiciary_r2_bucket, "Key": object_key,
                "ResponseContentDisposition": disposition},
        ExpiresIn=ttl,
    )


def r2_is_configured() -> bool:
    return bool(
        _intake_worker_base()
        or (
            settings.judiciary_r2_access_key_id
            and settings.judiciary_r2_secret_access_key
            and settings.judiciary_r2_endpoint
            and settings.judiciary_r2_bucket
        )
    )


def _intake_worker_base() -> str | None:
    if settings.intake_queue_worker_url and settings.intake_queue_token:
        return settings.intake_queue_worker_url.rstrip("/")
    return None


def _intake_worker_headers() -> dict[str, str]:
    token = settings.intake_queue_token or ""
    if not token:
        raise RuntimeError("INTAKE_QUEUE_TOKEN is not configured")
    return {"Authorization": f"Bearer {token}"}


def create_intake_upload(*, user_id: str, filename: str, content_type: str, size: int) -> dict[str, str | int]:
    """Issue a short-lived upload URL; use a signed Worker upload when configured."""
    if size < 1 or size > settings.max_upload_mb * 1024 * 1024:
        raise ValueError("Invalid upload size")
    safe_name = re.sub(r"[^\w. -]", "_", filename).strip(" .")[:180] or "document"
    owner = re.sub(r"[^a-zA-Z0-9_-]", "_", str(user_id))[:100]
    key = f"intake/{owner}/{uuid.uuid4().hex}/{safe_name}"
    mime = (content_type or "application/octet-stream")[:160]
    worker = _intake_worker_base()
    if worker:
        claims = {"key": key, "owner": owner, "content_type": mime, "size": size, "exp": int(time.time()) + 900}
        encoded = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).decode().rstrip("=")
        signature = hmac.new((settings.intake_queue_token or "").encode(), encoded.encode(), hashlib.sha256).digest()
        signed = encoded + "." + base64.urlsafe_b64encode(signature).decode().rstrip("=")
        url = f"{worker}/upload?token={signed}"
    else:
        url = _client().generate_presigned_url(
            "put_object",
            Params={"Bucket": settings.judiciary_r2_bucket, "Key": key, "ContentType": mime},
            ExpiresIn=max(60, min(int(settings.judiciary_r2_presign_ttl_seconds), 900)),
        )
    return {"key": key, "url": url, "content_type": mime, "size": size}


def read_intake_upload(*, object_key: str, user_id: str) -> tuple[str, bytes, str | None]:
    """Verify owner-scoped staging key and read the uploaded object for extraction."""
    owner = re.sub(r"[^a-zA-Z0-9_-]", "_", str(user_id))[:100]
    prefix = f"intake/{owner}/"
    if not object_key.startswith(prefix) or ".." in object_key.split("/"):
        raise ValueError("Invalid or unauthorized intake object key")
    worker = _intake_worker_base()
    if worker:
        response = httpx.post(
            f"{worker}/r2/read-intake-upload",
            headers=_intake_worker_headers(),
            json={"object_key": object_key, "user_id": owner},
            timeout=httpx.Timeout(60.0, connect=10.0),
        )
        response.raise_for_status()
        data = response.content
        content_type = response.headers.get("content-type")
    else:
        response = _client().get_object(Bucket=settings.judiciary_r2_bucket, Key=object_key)
        body = response["Body"]
        try:
            data = body.read(settings.max_upload_mb * 1024 * 1024 + 1)
        finally:
            body.close()
        content_type = response.get("ContentType")
    if not data or len(data) > settings.max_upload_mb * 1024 * 1024:
        raise ValueError("Uploaded object is empty or exceeds the file-size limit")
    filename = object_key.rsplit("/", 1)[-1]
    return filename, data, content_type


def delete_intake_upload(*, object_key: str, user_id: str) -> None:
    owner = re.sub(r"[^a-zA-Z0-9_-]", "_", str(user_id))[:100]
    if not object_key.startswith(f"intake/{owner}/") or ".." in object_key.split("/"):
        raise ValueError("Invalid intake object key")
    worker = _intake_worker_base()
    if worker:
        response = httpx.post(
            f"{worker}/r2/delete-intake-upload",
            headers=_intake_worker_headers(),
            json={"object_key": object_key, "user_id": owner},
            timeout=httpx.Timeout(20.0, connect=5.0),
        )
        response.raise_for_status()
        return
    _client().delete_object(Bucket=settings.judiciary_r2_bucket, Key=object_key)


def upload_intake_page_image(*, user_id: str, job_id: str, file_index: int, page_index: int, payload: bytes) -> str:
    """Store one rendered PDF page privately for the Cloudflare queue consumer."""
    if not payload or len(payload) > 12 * 1024 * 1024:
        raise ValueError("Invalid rendered page image")
    job_uuid = uuid.UUID(str(job_id))
    owner = re.sub(r"[^a-zA-Z0-9_-]", "_", str(user_id))[:100]
    if not owner or file_index < 0 or file_index > 9 or page_index < 0 or page_index > 99:
        raise ValueError("Invalid intake page identity")
    key = f"intake/{owner}/{job_uuid.hex}/pages/{file_index}/{page_index}.png"
    worker = _intake_worker_base()
    if worker:
        response = httpx.put(
            f"{worker}/r2/page-image",
            headers={
                **_intake_worker_headers(),
                "X-Intake-User": owner,
                "X-Intake-Job": str(job_uuid),
                "X-Intake-File": str(file_index),
                "X-Intake-Page": str(page_index),
                "Content-Type": "image/png",
            },
            content=payload,
            timeout=httpx.Timeout(30.0, connect=5.0),
        )
        response.raise_for_status()
    else:
        _client().put_object(
            Bucket=settings.judiciary_r2_bucket, Key=key, Body=payload,
            ContentLength=len(payload), ContentType="image/png",
            Metadata={"job-id": str(job_uuid), "file-index": str(file_index), "page-index": str(page_index)},
        )
    return key
