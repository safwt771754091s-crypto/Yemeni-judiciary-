"""Atomic preparation of private file objects and their durable job row.

This only reserves a job. It does not enqueue or execute it; callers must not
expose this as an asynchronous intake endpoint until a durable worker exists.
"""
from __future__ import annotations

from typing import Any

from app.db.intake_jobs import intake_jobs
from app.services.object_storage import object_storage


async def reserve_intake_job(
    *,
    owner_id: str,
    files: list[tuple[str, bytes, str | None]],
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist every file first, then create the job row; compensate on failure."""
    if not files or len(files) > 10:
        raise ValueError("عدد الملفات يجب أن يكون بين 1 و10")

    stored_keys: list[str] = []
    try:
        for filename, content, content_type in files:
            stored = await object_storage.put_case_file(
                owner_id=owner_id,
                filename=filename,
                content=content,
                content_type=content_type,
            )
            stored_keys.append(stored.key)

        return await intake_jobs.create(
            owner_id=owner_id,
            file_count=len(files),
            object_keys=stored_keys,
            metadata=metadata or {},
        )
    except Exception:
        # Best-effort compensation: never leave an accepted job pointing at a
        # partial upload set. Failed cleanup is observable by storage logs.
        for key in reversed(stored_keys):
            try:
                await object_storage.delete_case_file(key=key)
            except Exception:
                continue
        raise
