"""Durable intake-job records; this module does not start a worker.

Only authenticated owners can read their jobs. A queue/worker must be wired
before the API accepts background jobs; creating a row alone is not execution.
"""
from __future__ import annotations

import uuid
from typing import Any

from app.core.config import settings
from app.db.pool import database


class IntakeJobsUnavailable(RuntimeError):
    pass


class IntakeJobRepository:
    @property
    def persistent(self) -> bool:
        return settings.database_enabled

    async def create(
        self, *, owner_id: str, file_count: int, object_keys: list[str],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.persistent:
            raise IntakeJobsUnavailable("سجل المهام الدائم يتطلب اتصال PostgreSQL")
        job_id = uuid.uuid4()
        row = await database.fetchrow(
            """insert into intake_jobs
               (id, owner_id, status, file_count, object_keys, metadata)
               values ($1, $2, 'queued', $3, $4, $5::jsonb)
               returning id, owner_id, status, file_count, completed_files,
                         current_file, current_page, total_pages, attempts,
                         error_code, created_at, updated_at""",
            job_id, uuid.UUID(str(owner_id)), file_count, object_keys,
            metadata or {},
        )
        return dict(row)

    async def get_for_owner(self, *, job_id: str, owner_id: str) -> dict[str, Any] | None:
        if not self.persistent:
            raise IntakeJobsUnavailable("سجل المهام الدائم يتطلب اتصال PostgreSQL")
        row = await database.fetchrow(
            """select id, status, file_count, completed_files, current_file,
                      current_page, total_pages, attempts, error_code,
                      result, created_at, updated_at, started_at, finished_at
                 from intake_jobs where id = $1 and owner_id = $2""",
            uuid.UUID(str(job_id)), uuid.UUID(str(owner_id)),
        )
        return dict(row) if row else None

    async def update_progress(
        self, *, job_id: str, owner_id: str, status: str,
        completed_files: int, current_file: int | None = None,
        current_page: int | None = None, total_pages: int | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any] | None:
        allowed = {"queued", "running", "succeeded", "partial", "failed", "cancelled"}
        if status not in allowed:
            raise ValueError("حالة مهمة غير معتمدة")
        row = await database.fetchrow(
            """update intake_jobs
                  set status = $3, completed_files = $4, current_file = $5,
                      current_page = $6, total_pages = $7, error_code = $8,
                      started_at = case when $3 = 'running' then coalesce(started_at, now()) else started_at end,
                      finished_at = case when $3 in ('succeeded','partial','failed','cancelled') then now() else null end,
                      updated_at = now()
                where id = $1 and owner_id = $2
                returning id, status, file_count, completed_files, current_file,
                          current_page, total_pages, attempts, error_code,
                          created_at, updated_at, started_at, finished_at""",
            uuid.UUID(str(job_id)), uuid.UUID(str(owner_id)), status,
            completed_files, current_file, current_page, total_pages, error_code,
        )
        return dict(row) if row else None


intake_jobs = IntakeJobRepository()
