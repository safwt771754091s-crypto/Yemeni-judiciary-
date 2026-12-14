"""Bounded task runner for the unified judiciary agent.

Only deterministic, non-mutating operations are executable in this first runtime
slice. It never writes case records, changes platform configuration, deploys, or
issues a final ruling.
"""
from __future__ import annotations

import base64
import binascii
from typing import Any

from pydantic import BaseModel, Field

from app.core.config import settings
from app.schemas.legal import RetrievalQuery
from app.services.agent_ops import run_diagnostics
from app.services.document_extraction import SUPPORTED_SUFFIXES, extract_from_bytes, ocr_status
from app.services.intake import intake_service
from app.services.retrieval import retrieval_service


class AgentTask(BaseModel):
    operation: str = Field(min_length=3, max_length=40)
    query: str | None = Field(default=None, max_length=1000)
    case_text: str | None = Field(default=None, max_length=200_000)
    filename: str | None = Field(default=None, max_length=255)
    file_base64: str | None = None
    top_k: int = Field(default=8, ge=1, le=20)


CAPABILITIES: list[dict[str, Any]] = [
    {"id": "diagnostics", "label": "التشخيص التقني", "enabled": True, "mode": "read_only"},
    {"id": "legal_search", "label": "البحث في التشريعات اليمنية", "enabled": True, "mode": "read_only"},
    {"id": "case_classification", "label": "تصنيف الدعوى", "enabled": True, "mode": "analysis_only"},
    {"id": "document_extraction", "label": "استخراج نصوص الوثائق وOCR", "enabled": True, "mode": "no_persistence"},
    {"id": "repository_inventory", "label": "فهرسة مستودعات GitHub", "enabled": False, "mode": "requires_github_app"},
    {"id": "autonomous_code_repair", "label": "إصلاح الأكواد آلياً", "enabled": False, "mode": "requires_isolated_runner_and_review"},
    {"id": "workflow_automation", "label": "تشغيل الأتمتة الخارجية", "enabled": False, "mode": "requires_verified_provider_configuration"},
    {"id": "production_changes", "label": "تغييرات الإنتاج والبيانات", "enabled": False, "mode": "human_approval_required"},
]


def capability_status() -> dict[str, Any]:
    """Return real runtime capability flags, not aspirational claims."""
    ocr = ocr_status()
    return {
        "agent": "unified-judiciary-agent",
        "runtime": "limited_safe_execution",
        "capabilities": [
            {**item, "available": (
                bool(ocr.get("available")) if item["id"] == "document_extraction"
                else item["enabled"]
            )}
            for item in CAPABILITIES
        ],
        "constraints": {
            "case_record_mutations": False,
            "database_schema_changes": False,
            "production_deployment": False,
            "final_judgment_authority": False,
            "external_repository_code_execution": False,
        },
    }


async def execute_task(task: AgentTask) -> dict[str, Any]:
    """Run one allowlisted, bounded operation and return its evidence."""
    if task.operation == "diagnostics":
        return await run_diagnostics()

    if task.operation == "legal_search":
        query = (task.query or "").strip()
        if len(query) < 2:
            raise ValueError("أدخل عبارة قانونية لا تقل عن حرفين.")
        result = await retrieval_service.retrieve(
            RetrievalQuery(query=query, top_k=task.top_k)
        )
        return {
            "operation": task.operation,
            "query": query,
            "count": len(result),
            "results": [item.model_dump(mode="json") for item in result],
            "notice": "نتائج بحث مساعدة؛ يجب التحقق من النص الرسمي وسريانه قبل الاستناد القضائي.",
        }

    if task.operation == "case_classification":
        text = (task.case_text or "").strip()
        if len(text) < 20:
            raise ValueError("أدخل نصاً كافياً لتصنيف الدعوى (20 حرفاً على الأقل).")
        result = intake_service.classify(text)
        return {
            "operation": task.operation,
            "classification": result.model_dump(mode="json"),
            "notice": "تصنيف آلي أولي يحتاج مراجعة المختص، ولا يحدد الاختصاص القضائي نهائياً.",
        }

    if task.operation == "document_extraction":
        if not task.filename or not task.file_base64:
            raise ValueError("يلزم إرسال اسم الملف ومحتواه بترميز Base64.")
        import re
        import base64

        filename = task.filename.rsplit("/", 1)[-1].rsplit("\\\\", 1)[-1]
        if not re.fullmatch(r"[\\w. -]{1,255}", filename, flags=re.UNICODE):
            raise ValueError("اسم الملف غير صالح.")
        from pathlib import Path
        if Path(filename).suffix.lower() not in SUPPORTED_SUFFIXES:
            raise ValueError("صيغة الملف غير مدعومة.")
        try:
            raw = base64.b64decode(task.file_base64, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("محتوى الملف ليس Base64 صالحاً.") from None
        if not raw or len(raw) > settings.max_upload_mb * 1024 * 1024:
            raise ValueError(f"حجم الملف يجب ألا يتجاوز {settings.max_upload_mb} ميغابايت.")
        result = extract_from_bytes(filename, raw)
        return {
            "operation": task.operation,
            "filename": result.filename,
            "ok": result.ok,
            "text": result.text,
            "char_count": result.char_count,
            "page_count": result.page_count,
            "used_ocr": result.used_ocr,
            "pages": [
                {"number": page.number, "method": page.method, "char_count": len(page.text)}
                for page in result.pages
            ],
            "warnings": result.warnings,
            "error": result.error,
            "ocr_runtime": ocr_status(),
            "persisted": False,
        }

    raise ValueError("العملية غير مسموح بها. راجع قائمة قدرات الوكيل.")
