"""Read-only operational agent for safe platform diagnostics.

This first agent capability observes the live application and produces actionable
findings. It deliberately has no write tools: production mutations require a
separate, explicitly approved workflow.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.config import settings
from app.db.pool import database
from app.llm.provider import llm_provider
from app.services.document_extraction import ocr_status


async def run_diagnostics() -> dict[str, Any]:
    """Collect bounded, read-only health signals and explain operational gaps."""
    findings: list[dict[str, str]] = []
    checks: dict[str, Any] = {}

    try:
        db_connected = await database.healthy()
    except Exception:
        db_connected = False
    checks["database"] = {
        "configured": settings.database_enabled,
        "connected": bool(db_connected),
        "durable": bool(settings.database_enabled and db_connected),
    }
    if not settings.database_enabled:
        findings.append({
            "code": "DATABASE_NOT_CONFIGURED",
            "severity": "critical",
            "title": "قاعدة البيانات الدائمة غير مهيأة",
            "detail": "التشغيل الحالي قد يعتمد على ذاكرة مؤقتة؛ لا تعتمد عليه لحفظ القضايا.",
            "recommendation": "اربط قاعدة PostgreSQL الإنتاجية المعتمدة ثم تحقق من /health/ready.",
        })
    elif not db_connected:
        findings.append({
            "code": "DATABASE_UNAVAILABLE",
            "severity": "critical",
            "title": "تعذر الاتصال بقاعدة البيانات",
            "detail": "إعداد الاتصال موجود لكن فحص الاتصال لم ينجح.",
            "recommendation": "راجع اتصال قاعدة البيانات وسجلات الخدمة قبل إعادة المحاولة.",
        })

    try:
        ocr = ocr_status()
    except Exception:
        ocr = {"enabled": settings.ocr_enabled, "available": False, "engines": [], "languages": []}
    checks["ocr"] = ocr
    if not ocr.get("enabled"):
        findings.append({
            "code": "OCR_DISABLED",
            "severity": "critical",
            "title": "استخراج النصوص متوقف",
            "detail": "إعداد OCR_ENABLED معطل.",
            "recommendation": "فعّل OCR بعد التأكد من توفر محرك عربي صالح في بيئة النشر.",
        })
    elif not ocr.get("available"):
        findings.append({
            "code": "OCR_ENGINE_UNAVAILABLE",
            "severity": "critical",
            "title": "لا يوجد محرك OCR جاهز",
            "detail": "لم يُكتشف Tesseract باللغات المطلوبة ولا مزود OCR مهيأ.",
            "recommendation": "ثبّت Tesseract مع ara وeng في بيئة تشغيل تدعم الملفات التنفيذية، أو جهّز مزود OCR بديل.",
        })
    elif "gemini-vision" in (ocr.get("engines") or []) and "tesseract" not in (ocr.get("engines") or []):
        findings.append({
            "code": "OCR_SINGLE_PROVIDER",
            "severity": "warning",
            "title": "استخراج النص يعتمد على مزود خارجي واحد",
            "detail": "وجود مفتاح Gemini لا يثبت أن الحصة أو الفوترة متاحتان حالياً.",
            "recommendation": "أضف محرك OCR محلياً أو مزوداً احتياطياً، ولا تعتبر المفتاح وحده دليلاً على الجاهزية.",
        })

    checks["language_model"] = {
        "provider": llm_provider.name,
        "model": llm_provider.model,
        "offline_fallback": settings.llm_offline_fallback,
        "configured": settings.llm_provider != "mock",
    }
    if settings.llm_provider == "mock":
        findings.append({
            "code": "LLM_MOCK_PROVIDER",
            "severity": "warning",
            "title": "النموذج اللغوي يعمل بوضع الاختبار",
            "detail": "المزود الحالي mock وليس نموذجاً إنتاجياً.",
            "recommendation": "اضبط مزود نموذج إنتاجي ومفتاحه في إعدادات النشر دون تضمين الأسرار في المستودع.",
        })

    severity_order = {"critical": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda item: severity_order.get(item["severity"], 3))
    status = "critical" if any(f["severity"] == "critical" for f in findings) else (
        "warning" if findings else "healthy"
    )
    return {
        "agent": "judiciary-operations",
        "mode": "read_only",
        "status": status,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
        "findings": findings,
        "summary": {
            "total": len(findings),
            "critical": sum(f["severity"] == "critical" for f in findings),
            "warnings": sum(f["severity"] == "warning" for f in findings),
        },
        "safety": {
            "automatic_changes": False,
            "database_mutations": False,
            "case_content_access": False,
            "reason": "مرحلة التشخيص للقراءة فقط؛ الإصلاحات تحتاج موافقة منفصلة واختبارات.",
        },
    }
