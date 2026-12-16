"""Owner-only endpoints for the Judicial AI Office."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from app.api.deps import OwnerDep
from app.core.config import settings
from app.services.judicial_office import (
    analyze_intake_preview,
    office_status,
    workflow_plan,
)

router = APIRouter(prefix="/admin/judicial-office", tags=["judicial-ai-office"])


@router.get("", summary="حالة مكتب القاضي الذكي والوكلاء المسجلين")
async def get_office(_owner: OwnerDep) -> dict:
    return office_status()


@router.get("/workflows/{workflow_id}", summary="عرض خطة سير العمل القضائي")
async def get_workflow(workflow_id: str, _owner: OwnerDep) -> dict:
    try:
        return workflow_plan(workflow_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/analyze-preview",
    summary="تشغيل التحليل الأولي للملفات دون حفظ القضية",
    description=(
        "يشغّل استخراج المستندات وOCR وتفصيل الدعوى والتصنيف الموجودين في المنصة. "
        "لا ينشئ سجلاً ولا يستدعي مسودة الحكم أو الخدمات الخارجية."
    ),
)
async def analyze_preview(
    _owner: OwnerDep,
    files: Annotated[list[UploadFile] | None, File(description="ملفات القضية للتحليل المؤقت")] = None,
    text: Annotated[str | None, Form(description="نص إضافي اختياري")] = None,
    declared_case_type: Annotated[str | None, Form()] = None,
) -> dict:
    if len(files or []) > settings.max_upload_files:
        raise HTTPException(status_code=413, detail="عدد الملفات يتجاوز الحد المسموح.")
    uploads: list[tuple[str, bytes, str | None]] = []
    total_bytes = 0
    max_file_bytes = settings.max_upload_mb * 1024 * 1024
    for upload in files or []:
        if not upload.filename:
            continue
        filename = upload.filename.replace("\\", "/").rsplit("/", 1)[-1]
        # Read in bounded chunks so an oversized upload cannot be fully
        # buffered in memory before the size limit is enforced.
        content = bytearray()
        while True:
            remaining = max_file_bytes - len(content)
            chunk = await upload.read(min(1024 * 1024, remaining + 1))
            if not chunk:
                break
            content.extend(chunk)
            if len(content) > max_file_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"الملف {filename} تجاوز الحد الأقصى ({settings.max_upload_mb} م.ب).",
                )
        data = bytes(content)
        total_bytes += len(data)
        uploads.append((filename, data, upload.content_type))
    if len(uploads) > settings.max_upload_files:
        raise HTTPException(status_code=413, detail="عدد الملفات يتجاوز الحد المسموح.")
    if total_bytes > max_file_bytes * settings.max_upload_files:
        raise HTTPException(status_code=413, detail="إجمالي حجم الملفات يتجاوز الحد المسموح.")
    if not uploads and not (text and text.strip()):
        raise HTTPException(status_code=422, detail="أرسل ملفاً واحداً على الأقل أو نص القضية.")
    return await run_in_threadpool(
        analyze_intake_preview, uploads, text, declared_case_type
    )

[executed on device: localhost (92dad667-c9b2-4601-b71d-68120924cb5a)]