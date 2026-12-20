"""Private Cloudflare R2 object storage for original judiciary case documents.

The bucket stays private. Callers receive only short-lived, signed download URLs
after the API has checked the case access scope.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from urllib.parse import quote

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
    _client().put_object(
        Bucket=settings.judiciary_r2_bucket,
        Key=key,
        Body=payload,
        ContentLength=len(payload),
        ContentType=content_type or "application/octet-stream",
        Metadata={
            "case-id": str(case_uuid),
            "uploaded-by": user_uuid[:128],
            "sha256": digest,
        },
    )
    return {"key": key, "sha256": digest, "size": len(payload)}


def delete_case_document(*, object_key: str) -> None:
    """Best-effort cleanup for an object that failed to attach to its evidence row."""
    if not object_key.startswith("cases/") or ".." in object_key.split("/"):
        raise ValueError("Invalid judiciary object key")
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
    return _client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.judiciary_r2_bucket,
            "Key": object_key,
            "ResponseContentDisposition": disposition,
        },
        ExpiresIn=ttl,
    )


def r2_is_configured() -> bool:
    return bool(
        settings.judiciary_r2_access_key_id
        and settings.judiciary_r2_secret_access_key
        and settings.judiciary_r2_endpoint
        and settings.judiciary_r2_bucket
    )
