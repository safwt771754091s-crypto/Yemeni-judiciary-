"""Owner-scoped asynchronous PDF OCR jobs and authenticated Worker callbacks."""
from __future__ import annotations

import hmac
import re
import uuid
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.api.deps import CurrentUserDep
from app.core.config import settings
from app.core.logging import get_logger
from app.db.pool import database
from app.services.document_extraction import ocr_page_image_bytes, render_pdf_pages_for_queue
from app.services.r2_storage import read_intake_upload, upload_intake_page_image

router = APIRouter(tags=["intake-jobs"])
logger = get_logger(__name__)


class IntakeJobCreate(BaseModel):
    object_keys: list[str] = Field(min_length=1, max_length=10)


class PageRegistration(BaseModel):
    job_id: uuid.UUID
    file_index: int = Field(ge=0, le=9)
    object_key: str = Field(min_length=1, max_length=512)
    page_count: int = Field(ge=1, le=100)


class PageResult(BaseModel):
    job_id: uuid.UUID
    file_index: int = Field(ge=0, le=9)
    page_index: int = Field(ge=0, le=99)
    extracted_text: str = Field(max_length=200_000)


class PageFailure(BaseModel):
    job_id: uuid.UUID
    file_index: int = Field(ge=0, le=9)
    page_index: int = Field(ge=0, le=99)
    error: str = Field(default="OCR failed", max_length=1000)

class FileFailure(BaseModel):
    job_id: uuid.UUID
    file_index: int = Field(ge=0, le=9)
    error: str = Field(default="PDF rendering failed", max_length=1000)


def _owner_id(user: dict[str, Any]) -> str:
    value = user.get("id")
    if value is None or not str(value).strip():
        raise HTTPException(status_code=401, detail="تعذر تحديد هوية المستخدم")
    return str(value)


def _owner_prefix(user_id: str) -> str:
    owner = re.sub(r"[^a-zA-Z0-9_-]", "_", user_id)[:100]
    return f"intake/{owner}/"


def _require_callback_token(token: str | None) -> None:
    supplied = (token or "").removeprefix("Bearer ").strip()
    # The Worker authenticates queue submissions and callbacks with the same
    # preview-scoped secret. Accept the dedicated callback secret as well so
    # deployments can rotate to separate credentials without downtime.
    expected_tokens = {
        value for value in (settings.intake_callback_token, settings.intake_queue_token)
        if value
    }
    if not supplied or not any(
        hmac.compare_digest(supplied.encode(), expected.encode())
        for expected in expected_tokens
    ):
        raise HTTPException(status_code=401, detail="Unauthorized")


async def _refresh_job_state(conn, job_id: uuid.UUID) -> None:
    # Serialize page callbacks before counting, so concurrent completions cannot
    # publish stale counters or move a terminal job back to processing.
    job = await conn.fetchrow(
        "select source_file_count, total_pages, status from intake_jobs where id = $1 for update",
        job_id,
    )
    if not job or job["status"] in {"completed", "failed"}:
        return
    counts = await conn.fetchrow(
        """
        select count(*) filter (where status = 'completed')::int as completed,
               count(*) filter (where status = 'failed')::int as failed,
               count(distinct file_index)::int as registered_files
          from intake_job_pages where job_id = $1
        """,
        job_id,
    )
    completed = int(counts["completed"] or 0)
    failed = int(counts["failed"] or 0)
    all_files_registered = int(counts["registered_files"] or 0) == int(job["source_file_count"])
    all_pages_finished = completed + failed == int(job["total_pages"]) and int(job["total_pages"]) > 0
    state = "failed" if all_pages_finished and all_files_registered and failed else "completed" if all_pages_finished and all_files_registered else "processing"
    await conn.execute(
        """
        update intake_jobs
           set processed_pages = $2, failed_pages = $3, status = $4,
               updated_at = now(),
               completed_at = case when $4 in ('completed','failed') then coalesce(completed_at, now()) else completed_at end
         where id = $1 and status not in ('completed', 'failed')
        """,
        job_id, completed, failed, state,
    )


@router.post("/cases/intake/jobs", status_code=202, summary="بدء استخراج PDF في مهمة خلفية")
async def create_intake_job(payload: IntakeJobCreate, user: CurrentUserDep) -> dict[str, Any]:
    if not settings.database_enabled:
        raise HTTPException(status_code=503, detail="قاعدة البيانات الدائمة غير متاحة")
    if not settings.intake_queue_worker_url or not settings.intake_queue_token:
        raise HTTPException(status_code=503, detail="معالجة PDF الخلفية غير مهيأة بعد")
    owner_id = _owner_id(user)
    prefix = _owner_prefix(owner_id)
    keys = payload.object_keys
    if len(set(keys)) != len(keys) or any(
        not key.startswith(prefix) or ".." in key.split("/") or not key.lower().endswith(".pdf")
        for key in keys
    ):
        raise HTTPException(status_code=422, detail="مرجع ملف PDF غير صالح أو لا يخص المستخدم")
    job_id = uuid.uuid4()
    await database.execute(
        """
        insert into intake_jobs (id, owner_id, status, request_payload, source_file_count)
        values ($1, $2, 'queued', $3::jsonb, $4)
        """,
        job_id, owner_id, {"object_keys": keys}, len(keys),
    )
    worker_url = settings.intake_queue_worker_url.rstrip("/") + "/enqueue-pdf"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as client:
            response = await client.post(
                worker_url,
                headers={"Authorization": f"Bearer {settings.intake_queue_token}"},
                json={"job_id": str(job_id), "files": [
                    {"file_index": index, "object_key": object_key}
                    for index, object_key in enumerate(keys)
                ]},
            )
            if not response.is_success:
                raise RuntimeError(f"queue rejected PDF batch: HTTP {response.status_code}")
    except Exception as exc:
        logger.exception("Could not enqueue PDF intake job", extra={"job_id": str(job_id)})
        await database.execute(
            "update intake_jobs set status='failed', last_error=$2, updated_at=now(), completed_at=now() where id=$1",
            job_id, "تعذر إرسال ملف PDF إلى قائمة المعالجة",
        )
        raise HTTPException(status_code=502, detail="تعذر بدء معالجة الملف؛ لم تُحذف النسخة المرفوعة") from exc
    await database.execute(
        "update intake_jobs set status='processing', started_at=coalesce(started_at, now()), updated_at=now() where id=$1 and status='queued'",
        job_id,
    )
    return {"job_id": str(job_id), "status": "processing", "source_file_count": len(keys)}


@router.get("/cases/intake/jobs/{job_id}", summary="متابعة مهمة استخراج PDF")
async def get_intake_job(job_id: uuid.UUID, user: CurrentUserDep) -> dict[str, Any]:
    row = await database.fetchrow(
        """
        select id, status, source_file_count, total_pages, processed_pages, failed_pages,
               last_error, created_at, updated_at, completed_at
          from intake_jobs where id=$1 and owner_id=$2
        """,
        job_id, _owner_id(user),
    )
    if not row:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة")
    result = dict(row)
    if result["status"] in {"completed", "failed"}:
        pages = await database.fetch(
            """
            select file_index, page_index, status, extracted_text, last_error
              from intake_job_pages where job_id=$1
             order by file_index, page_index
            """,
            job_id,
        )
        result["extracted_text"] = "\n\n".join(
            str(page["extracted_text"] or "").strip()
            for page in pages if page["status"] == "completed" and page["extracted_text"]
        )
        result["page_errors"] = [
            {"file_index": p["file_index"], "page_index": p["page_index"], "error": p["last_error"]}
            for p in pages if p["status"] == "failed"
        ]
    return result


@router.post("/internal/intake-jobs/register", include_in_schema=False)
async def register_job_pages(
    payload: PageRegistration,
    x_intake_worker_token: Annotated[str | None, Header(alias="Authorization")] = None,
) -> dict[str, bool]:
    _require_callback_token(x_intake_worker_token)
    async with database.transaction() as conn:
        job = await conn.fetchrow(
            "select request_payload, source_file_count from intake_jobs where id=$1 for update",
            payload.job_id,
        )
        if not job or payload.file_index >= int(job["source_file_count"]):
            raise HTTPException(status_code=404, detail="Job not found")
        keys = (job["request_payload"] or {}).get("object_keys", [])
        if payload.file_index >= len(keys) or keys[payload.file_index] != payload.object_key:
            raise HTTPException(status_code=403, detail="Object does not belong to this job")
        current = await conn.fetchrow(
            "select status from intake_jobs where id=$1",
            payload.job_id,
        )
        if current["status"] in {"completed", "failed"}:
            raise HTTPException(status_code=409, detail="Intake job is already terminal")
        for page_index in range(payload.page_count):
            await conn.execute(
                """
                insert into intake_job_pages (job_id, file_index, page_index, object_key)
                values ($1,$2,$3,$4) on conflict (job_id,file_index,page_index) do nothing
                """,
                payload.job_id, payload.file_index, page_index, payload.object_key,
            )
        await conn.execute(
            "update intake_jobs set total_pages=(select count(*) from intake_job_pages where job_id=$1), status='processing', updated_at=now() where id=$1",
            payload.job_id,
        )
    return {"accepted": True}


@router.post("/internal/intake-jobs/render", include_in_schema=False)
async def render_job_pdf(
    request: Request,
    x_intake_worker_token: Annotated[str | None, Header(alias="X-Intake-Worker-Token")] = None,
    x_intake_job: Annotated[str | None, Header(alias="X-Intake-Job")] = None,
    x_intake_file: Annotated[str | None, Header(alias="X-Intake-File")] = None,
) -> dict[str, Any]:
    """Render one queued PDF in the Vercel FastAPI function, outside the upload request."""
    _require_callback_token(x_intake_worker_token)
    try:
        job_id = uuid.UUID(str(x_intake_job))
        file_index = int(str(x_intake_file))
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Invalid PDF task identity") from None
    if not 0 <= file_index <= 9:
        raise HTTPException(status_code=422, detail="PDF file index is out of range")
    job = await database.fetchrow(
        "select owner_id, request_payload, source_file_count, status from intake_jobs where id=$1",
        job_id,
    )
    if not job or file_index >= int(job["source_file_count"]):
        raise HTTPException(status_code=404, detail="PDF job not found")
    if job["status"] in {"completed", "failed"}:
        return {
            "job_id": str(job_id), "file_index": file_index,
            "terminal": True, "page_image_keys": [],
        }
    keys = (job["request_payload"] or {}).get("object_keys", [])
    if file_index >= len(keys):
        raise HTTPException(status_code=404, detail="PDF object not registered")
    object_key = keys[file_index]
    owner_id = str(job["owner_id"])
    try:
        _filename, pdf_bytes, _mime = await run_in_threadpool(
            read_intake_upload, object_key=object_key, user_id=owner_id
        )
        page_images = await run_in_threadpool(render_pdf_pages_for_queue, pdf_bytes, max_pages=100)
        page_image_keys: list[str] = []
        for page_index, image_bytes in enumerate(page_images):
            page_image_keys.append(await run_in_threadpool(
                upload_intake_page_image, user_id=owner_id, job_id=str(job_id),
                file_index=file_index, page_index=page_index, payload=image_bytes
            ))
    except Exception as exc:
        logger.exception("Queued PDF rendering failed", extra={"job_id": str(job_id), "file_index": file_index})
        raise HTTPException(status_code=422, detail="تعذر تحويل ملف PDF إلى صفحات قابلة للمعالجة") from exc
    return {"job_id": str(job_id), "file_index": file_index, "object_key": object_key,
            "page_image_keys": page_image_keys}


@router.post("/internal/intake-jobs/ocr", include_in_schema=False)
async def ocr_job_page(
    request: Request,
    x_intake_worker_token: Annotated[str | None, Header(alias="X-Intake-Worker-Token")] = None,
    x_intake_job: Annotated[str | None, Header(alias="X-Intake-Job")] = None,
    x_intake_file: Annotated[str | None, Header(alias="X-Intake-File")] = None,
    x_intake_page: Annotated[str | None, Header(alias="X-Intake-Page")] = None,
) -> dict[str, bool]:
    """Legacy authenticated local-Tesseract callback; queue OCR uses Workers AI."""
    _require_callback_token(x_intake_worker_token)
    try:
        job_id = uuid.UUID(str(x_intake_job))
        file_index = int(str(x_intake_file))
        page_index = int(str(x_intake_page))
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Invalid page identity") from None
    if not 0 <= file_index <= 9 or not 0 <= page_index <= 99:
        raise HTTPException(status_code=422, detail="Page identity is out of range")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type != "image/png":
        raise HTTPException(status_code=415, detail="OCR page must be PNG")
    image_bytes = await request.body()
    if not image_bytes or len(image_bytes) > 12 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="OCR page image is empty or too large")
    exists = await database.fetchrow(
        """
        select p.status as page_status, j.status as job_status
          from intake_job_pages p
          join intake_jobs j on j.id = p.job_id
         where p.job_id=$1 and p.file_index=$2 and p.page_index=$3
        """,
        job_id, file_index, page_index,
    )
    if not exists:
        raise HTTPException(status_code=404, detail="Page task not registered")
    if exists["job_status"] in {"completed", "failed"}:
        raise HTTPException(status_code=409, detail="Intake job is already terminal")
    # Queue delivery is at-least-once. If OCR was committed but the Worker
    # missed the response, acknowledge the retry without running OCR again.
    if exists["page_status"] == "completed":
        return {"accepted": True, "ocr_engine": "tesseract", "duplicate": True}
    try:
        extracted = await run_in_threadpool(ocr_page_image_bytes, image_bytes)
    except Exception as exc:
        logger.warning(
            "Cloudflare container Tesseract OCR failed",
            extra={"job_id": str(job_id), "file_index": file_index, "page_index": page_index,
                   "error": " ".join(str(exc).split())[:300]},
        )
        raise HTTPException(status_code=503, detail="Arabic Tesseract OCR failed") from None
    # A successful Tesseract process is not the same as a successful
    # extraction. Never mark a blank page completed: the UI would otherwise
    # report a completed job with no text and no page-level explanation.
    if not extracted.strip():
        async with database.transaction() as conn:
            await conn.execute(
                """update intake_job_pages
                      set status='failed', extracted_text=null,
                          last_error=$4, completed_at=now(), updated_at=now()
                    where job_id=$1 and file_index=$2 and page_index=$3
                      and status <> 'completed'""",
                job_id, file_index, page_index,
                "لم يستخرج Tesseract نصاً من صورة الصفحة؛ يلزم فحص جودة الصورة أو إعادة تصويرها.",
            )
            await _refresh_job_state(conn, job_id)
        return {"accepted": True, "ocr_engine": "tesseract", "empty": True}

    async with database.transaction() as conn:
        await conn.execute(
            """update intake_job_pages
                  set status='completed', extracted_text=$4, last_error=null,
                      completed_at=now(), updated_at=now()
                where job_id=$1 and file_index=$2 and page_index=$3
                  and status <> 'completed'""",
            job_id, file_index, page_index, extracted,
        )
        await _refresh_job_state(conn, job_id)
    return {"accepted": True, "ocr_engine": "tesseract"}


@router.post("/internal/intake-jobs/page", include_in_schema=False)
async def store_job_page(
    payload: PageResult,
    x_intake_worker_token: Annotated[str | None, Header(alias="X-Intake-Worker-Token")] = None,
) -> dict[str, bool]:
    _require_callback_token(x_intake_worker_token)
    async with database.transaction() as conn:
        updated = await conn.execute(
            """
            update intake_job_pages
               set status='completed', extracted_text=$4, last_error=null,
                   completed_at=now(), updated_at=now()
             where job_id=$1 and file_index=$2 and page_index=$3
               and status <> 'completed'
               and exists (
                   select 1 from intake_jobs
                    where intake_jobs.id = intake_job_pages.job_id
                      and intake_jobs.status not in ('completed', 'failed')
               )
            """,
            payload.job_id, payload.file_index, payload.page_index, payload.extracted_text,
        )
        if updated.endswith(" 0"):
            current = await conn.fetchrow(
                """
                select p.status as page_status, j.status as job_status
                  from intake_job_pages p
                  join intake_jobs j on j.id = p.job_id
                 where p.job_id=$1 and p.file_index=$2 and p.page_index=$3
                """,
                payload.job_id, payload.file_index, payload.page_index,
            )
            if not current:
                raise HTTPException(status_code=404, detail="Page task not found")
            if current["page_status"] == "completed" or current["job_status"] in {"completed", "failed"}:
                return {"accepted": True}
        await _refresh_job_state(conn, payload.job_id)
    return {"accepted": True}


@router.post("/internal/intake-jobs/file-failed", include_in_schema=False)
async def fail_job_file(
    payload: FileFailure,
    x_intake_worker_token: Annotated[str | None, Header(alias="X-Intake-Worker-Token")] = None,
) -> dict[str, bool]:
    _require_callback_token(x_intake_worker_token)
    async with database.transaction() as conn:
        job = await conn.fetchrow(
            "select source_file_count, request_payload, status from intake_jobs where id=$1 for update",
            payload.job_id,
        )
        if not job or payload.file_index >= int(job["source_file_count"]):
            raise HTTPException(status_code=404, detail="Job not found")
        if job["status"] in {"completed", "failed"}:
            return {"accepted": True, "terminal": True}
        keys = (job["request_payload"] or {}).get("object_keys", [])
        if payload.file_index >= len(keys):
            raise HTTPException(status_code=404, detail="PDF object not registered")
        # Represent a failed file as a failed page so aggregate completion
        # remains correct when a job contains multiple PDFs.
        await conn.execute(
            """insert into intake_job_pages
                   (job_id, file_index, page_index, object_key, status, last_error, completed_at)
               values ($1, $2, 0, $3, 'failed', $4, now())
               on conflict (job_id, file_index, page_index) do update
                   set status='failed', last_error=excluded.last_error,
                       completed_at=now(), updated_at=now()
               where intake_job_pages.status <> 'completed'""",
            payload.job_id, payload.file_index, keys[payload.file_index],
            f"ملف PDF رقم {payload.file_index + 1}: {payload.error[:900]}",
        )
        await conn.execute(
            "update intake_jobs set total_pages=(select count(*) from intake_job_pages where job_id=$1), updated_at=now() where id=$1",
            payload.job_id,
        )
        await _refresh_job_state(conn, payload.job_id)
    return {"accepted": True}


@router.post("/internal/intake-jobs/failed", include_in_schema=False)
async def fail_job_page(
    payload: PageFailure,
    x_intake_worker_token: Annotated[str | None, Header(alias="X-Intake-Worker-Token")] = None,
) -> dict[str, bool]:
    _require_callback_token(x_intake_worker_token)
    async with database.transaction() as conn:
        updated = await conn.execute(
            """
            update intake_job_pages
               set status='failed', last_error=$4, updated_at=now()
             where job_id=$1 and file_index=$2 and page_index=$3
               and status <> 'completed'
               and exists (
                   select 1 from intake_jobs
                    where intake_jobs.id = intake_job_pages.job_id
                      and intake_jobs.status not in ('completed', 'failed')
               )
            """,
            payload.job_id, payload.file_index, payload.page_index, payload.error[:1000],
        )
        if updated.endswith(" 0"):
            raise HTTPException(status_code=404, detail="Page task not found")
        await _refresh_job_state(conn, payload.job_id)
    return {"accepted": True}
