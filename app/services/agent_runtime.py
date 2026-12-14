"""Bounded task runner for the unified judiciary agent.

Only deterministic, non-mutating operations are executable in this first runtime
slice. It never writes case records, changes platform configuration, deploys, or
issues a final ruling.
"""
from __future__ import annotations

import base64
import binascii
import re
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.schemas.legal import RetrievalQuery
from app.services.agent_ops import run_diagnostics
from app.services.case_details import case_details_extractor
from app.services.document_extraction import (
    SUPPORTED_SUFFIXES,
    extract_from_bytes,
    ocr_status,
)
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
    {"id": "repository_inventory", "label": "جرد مستودعات GitHub العامة", "enabled": True, "mode": "read_only_public_api"},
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
                else (bool(settings.github_owner) if item["id"] == "repository_inventory" else item["enabled"])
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


async def run_intake_agent(
    files: list[tuple[str, bytes, str | None]],
    extra_text: str | None,
    declared_case_type: str | None = None,
) -> dict[str, Any]:
    """Coordinate OCR, case structuring, classification, and review for every upload.

    This is the automatic intake entry point used by the case-upload route. It
    reuses the platform's vetted extractors and providers; it does not execute
    repository code, persist raw documents, or make judicial decisions.
    """
    documents, warnings = await run_in_threadpool(intake_service.read_documents, files)
    combined_text = await run_in_threadpool(
        intake_service.combine_text, documents, extra_text
    )
    if not combined_text.strip():
        return {
            "documents": documents,
            "combined_text": combined_text,
            "details": None,
            "classification": None,
            "warnings": warnings,
            "review_gaps": [],
            "agent": "unified-judiciary-agent/intake",
        }

    details = await run_in_threadpool(case_details_extractor.extract, combined_text)
    classification = await run_in_threadpool(
        intake_service.classify,
        combined_text,
        declared_case_type=declared_case_type,
        details=details,
    )
    review_gaps = await run_in_threadpool(
        intake_service.assess_gaps, details, classification
    )
    warnings.extend(details.notes)
    warnings.extend(review_gaps)
    return {
        "documents": documents,
        "combined_text": combined_text,
        "details": details,
        "classification": classification,
        "warnings": warnings,
        "review_gaps": review_gaps,
        "agent": "unified-judiciary-agent/intake",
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

    if task.operation == "repository_inventory":
        owner = settings.github_owner.strip()
        if not owner:
            raise ValueError("لم يتم تحديد مالك مستودعات GitHub في إعدادات المنصة.")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
                response = await client.get(
                    f"https://api.github.com/users/{owner}/repos",
                    params={"type": "owner", "per_page": 100, "sort": "updated"},
                    headers=headers,
                )
                response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 403:
                raise ValueError("رفض GitHub الطلب أو تم تجاوز حد الطلبات؛ أعد المحاولة لاحقاً أو اربط رمز قراءة محدود الصلاحيات.") from None
            if exc.response.status_code == 404:
                raise ValueError("لم يعثر GitHub على حساب المستودعات المحدد.") from None
            raise ValueError(f"تعذر جرد مستودعات GitHub (HTTP {exc.response.status_code}).") from None
        except httpx.HTTPError:
            raise ValueError("تعذر الاتصال بـ GitHub حالياً؛ لم يتم تغيير أي بيانات.") from None
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("استجابة GitHub غير متوقعة.")
        repositories = [
            {
                "name": item.get("name"),
                "full_name": item.get("full_name"),
                "url": item.get("html_url"),
                "visibility": item.get("visibility", "public"),
                "default_branch": item.get("default_branch"),
                "language": item.get("language"),
                "license": (item.get("license") or {}).get("spdx_id"),
                "updated_at": item.get("updated_at"),
                "archived": bool(item.get("archived")),
            }
            for item in payload[:100]
            if isinstance(item, dict) and not item.get("fork", False)
        ]
        return {
            "operation": task.operation,
            "owner": owner,
            "count": len(repositories),
            "repositories": repositories,
            "scope": "metadata_only_no_source_download_no_code_execution",
            "notice": "هذا جرد للبيانات الوصفية فقط؛ فحص الشيفرة والتراخيص والتبعيات يتطلب مرحلة فهرسة مستقلة.",
        }

    if task.operation == "case_classification":
        text = (task.case_text or "").strip()
        if len(text) < 20:
            raise ValueError("أدخل نصاً كافياً لتصنيف الدعوى (20 حرفاً على الأقل).")
        details = await run_in_threadpool(case_details_extractor.extract, text)
        result = await run_in_threadpool(
            intake_service.classify, text, details=details
        )
        gaps = intake_service.assess_gaps(details, result)
        return {
            "operation": task.operation,
            "extracted_case_details": details.model_dump(),
            "classification": result.model_dump(),
            "required_human_review": gaps,
            "notice": "استخراج وتصنيف أولي قائم على النص؛ يجب مراجعة الأسماء والوقائع والطلبات والاختصاص يدوياً، ولا يصدر حكماً.",
        }

    if task.operation == "document_extraction":
        if not task.filename or not task.file_base64:
            raise ValueError("يلزم إرسال اسم الملف ومحتواه بترميز Base64.")

        filename = task.filename.replace("\\", "/").rsplit("/", 1)[-1]
        if not re.fullmatch(r"[\w. -]{1,255}", filename, flags=re.UNICODE):
            raise ValueError("اسم الملف غير صالح.")
        if Path(filename).suffix.lower() not in SUPPORTED_SUFFIXES:
            raise ValueError("صيغة الملف غير مدعومة.")
        try:
            raw = base64.b64decode(task.file_base64, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("محتوى الملف ليس Base64 صالحاً.") from None
        if not raw or len(raw) > settings.max_upload_mb * 1024 * 1024:
            raise ValueError(f"حجم الملف يجب ألا يتجاوز {settings.max_upload_mb} ميغابايت.")
        result = await run_in_threadpool(extract_from_bytes, filename, raw)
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
