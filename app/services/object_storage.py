"""Private, optional S3-compatible storage for case attachments.

The adapter is deliberately fail-closed: it never falls back to a local
filesystem on serverless hosts and never reports an upload as durable unless
Neon Object Storage credentials and a bucket are configured.
"""
from __future__ import annotations

import asyncio
import mimetypes
import uuid
from dataclasses import dataclass
from typing import Any

from app.core.config import settings


class ObjectStorageNotConfigured(RuntimeError):
    """Raised when durable object storage is not configured."""


@dataclass(frozen=True)
class StoredObject:
    bucket: str
    key: str
    content_type: str
    size_bytes: int


class NeonObjectStorage:
    """Small private-object adapter; credentials are read only from env config."""

    def __init__(self) -> None:
        self.bucket = settings.object_storage_bucket
        self.endpoint = settings.aws_endpoint_url_s3
        self.region = settings.aws_region
        self.access_key = settings.aws_access_key_id
        self.secret_key = settings.aws_secret_access_key

    @property
    def configured(self) -> bool:
        return all((self.bucket, self.endpoint, self.region, self.access_key, self.secret_key))

    def _client(self) -> Any:
        if not self.configured:
            raise ObjectStorageNotConfigured(
                "التخزين الدائم غير مهيأ؛ لم يتم قبول الملف كمرفق محفوظ"
            )
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover - dependency is in runtime
            raise ObjectStorageNotConfigured("مكتبة تخزين الملفات غير مثبتة") from exc
        return boto3.client(
            "s3",
            endpoint_url=self.endpoint,
            region_name=self.region,
            aws_access_key_id=self.access_key,
            aws_secret_access_key=self.secret_key,
            config=__import__("botocore.config", fromlist=["Config"]).Config(
                s3={"addressing_style": "path"},
                retries={"max_attempts": 2, "mode": "standard"},
                connect_timeout=5,
                read_timeout=30,
            ),
        )

    async def put_case_file(
        self, *, owner_id: str, filename: str, content: bytes,
        content_type: str | None = None,
    ) -> StoredObject:
        """Upload bytes under an opaque, owner-scoped key; never trust filenames."""
        if not content:
            raise ValueError("لا يمكن حفظ ملف فارغ")
        resolved_type = content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        suffix = mimetypes.guess_extension(resolved_type) or ""
        key = f"case-attachments/{owner_id}/{uuid.uuid4().hex}{suffix}"
        client = self._client()
        await asyncio.to_thread(
            client.put_object,
            Bucket=self.bucket,
            Key=key,
            Body=content,
            ContentType=resolved_type,
            Metadata={"owner-id": str(owner_id)},
        )
        return StoredObject(
            bucket=self.bucket, key=key, content_type=resolved_type,
            size_bytes=len(content),
        )

    async def delete_case_file(self, *, key: str) -> None:
        """Remove an object created by a failed multi-file intake reservation."""
        client = self._client()
        await asyncio.to_thread(client.delete_object, Bucket=self.bucket, Key=key)

    async def get_case_file(self, *, key: str) -> bytes:
        """Read an object by its database key; callers must authorize ownership first."""
        client = self._client()
        response = await asyncio.to_thread(
            client.get_object, Bucket=self.bucket, Key=key
        )
        body = response.get("Body")
        if body is None:
            raise FileNotFoundError("الملف غير موجود في التخزين")
        return await asyncio.to_thread(body.read)


object_storage = NeonObjectStorage()
