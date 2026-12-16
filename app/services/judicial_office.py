"""Registry and deterministic workflow blueprint for the Judicial AI Office.

This first slice is deliberately read-only: it describes the real specialist
roles and the existing platform operations without creating case records,
calling an LLM, or claiming that work has been completed.
"""
from __future__ import annotations

from typing import Any

AGENTS: tuple[dict[str, Any], ...] = (
    {"id": "judicial_assistant", "name": "المساعد القضائي", "title": "منسق العمليات القضائية", "department": "exec", "kind": "assistant", "responsibility": "استقبال المهمة وتقسيمها ومتابعة تسليم النتائج.", "capabilities": ["workflow_coordination", "progress_tracking"], "authority": "coordination_only"},
    {"id": "document_examiner", "name": "فاحص المستندات", "title": "أخصائي فحص الوثائق", "department": "documents", "kind": "specialist", "responsibility": "فحص صيغ الملفات وعدد الصفحات وجودة الصور والتنبيه إلى النواقص.", "capabilities": ["document_validation", "page_inventory"], "authority": "read_only"},
    {"id": "arabic_ocr", "name": "خبير التعرف الضوئي", "title": "أخصائي OCR عربي", "department": "documents", "kind": "specialist", "responsibility": "استخراج النصوص مع بيان الصفحة وطريقة الاستخراج والتحذيرات.", "capabilities": ["text_extraction", "ocr_quality_reporting"], "authority": "no_persistence"},
    {"id": "case_analyst", "name": "محلل الدعوى", "title": "محلل الوقائع والطلبات", "department": "analysis", "kind": "specialist", "responsibility": "تنظيم الوقائع والأطراف والطلبات والدفوع دون استكمال المعلومات المفقودة بالتخمين.", "capabilities": ["case_detail_extraction", "gap_detection"], "authority": "analysis_only"},
    {"id": "classification_specialist", "name": "مصنف القضايا", "title": "أخصائي التصنيف القضائي", "department": "analysis", "kind": "specialist", "responsibility": "اقتراح تصنيف أولي مع إظهار درجة الثقة والحاجة إلى المراجعة.", "capabilities": ["case_classification", "routing_suggestion"], "authority": "analysis_only"},
    {"id": "procedure_reviewer", "name": "مراجع الإجراءات", "title": "مراجع التسلسل الإجرائي", "department": "review", "kind": "specialist", "responsibility": "رصد المستندات والإجراءات والتواريخ المتاحة والتعارضات الظاهرة.", "capabilities": ["timeline_review", "missing_document_flags"], "authority": "review_only"},
    {"id": "legal_researcher", "name": "الباحث القانوني", "title": "باحث التشريعات اليمنية", "department": "legal", "kind": "specialist", "responsibility": "استرجاع النصوص القانونية ذات الصلة مع التنبيه إلى ضرورة التحقق من المصدر الرسمي والسريان.", "capabilities": ["legal_retrieval", "source_traceability"], "authority": "read_only"},
    {"id": "draft_reviewer", "name": "مراجع مسودة الحكم", "title": "مراجع الاتساق القضائي", "department": "review", "kind": "specialist", "responsibility": "فحص اتساق المسودة مع الوقائع والطلبات والأدلة المعروضة دون اعتمادها.", "capabilities": ["draft_consistency_review", "citation_checks"], "authority": "review_only"},
)

WORKFLOWS: dict[str, tuple[dict[str, str], ...]] = {
    "document_intake": (
        {"id": "inspect", "agent": "document_examiner", "operation": "document_validation", "title": "فحص المستندات والصفحات"},
        {"id": "extract", "agent": "arabic_ocr", "operation": "document_extraction", "title": "استخراج النصوص وOCR"},
        {"id": "analyse", "agent": "case_analyst", "operation": "case_detail_extraction", "title": "استخراج عناصر الدعوى"},
        {"id": "classify", "agent": "classification_specialist", "operation": "case_classification", "title": "اقتراح تصنيف الدعوى"},
        {"id": "procedure", "agent": "procedure_reviewer", "operation": "procedure_review", "title": "مراجعة التسلسل الإجرائي"},
        {"id": "legal", "agent": "legal_researcher", "operation": "legal_retrieval", "title": "استرجاع النصوص القانونية"},
        {"id": "review", "agent": "draft_reviewer", "operation": "consistency_review", "title": "مراجعة الاتساق وإظهار النواقص"},
    ),
}


def office_status() -> dict[str, Any]:
    """Expose the office registry and honest execution boundaries."""
    return {
        "office": "مكتب القاضي الذكي",
        "version": 1,
        "mode": "workflow_blueprint",
        "agents": [dict(agent) for agent in AGENTS],
        "workflows": [
            {"id": workflow_id, "title": "استلام وتحليل مستندات القضية", "steps": len(steps)}
            for workflow_id, steps in WORKFLOWS.items()
        ],
        "safety": {
            "case_record_writes": False,
            "database_mutations": False,
            "external_messages": False,
            "automatic_judgment": False,
            "human_review_required": True,
        },
        "notice": "هذا سجل الوكلاء وخريطة سير العمل؛ لا يعني أن المهام نُفذت على قضية.",
    }


def workflow_plan(workflow_id: str) -> dict[str, Any]:
    """Return a validated, ordered task plan without executing any step."""
    steps = WORKFLOWS.get(workflow_id)
    if steps is None:
        raise ValueError("مسار العمل المطلوب غير معروف.")
    agent_ids = {agent["id"] for agent in AGENTS}
    if any(step["agent"] not in agent_ids for step in steps):
        raise RuntimeError("تعريف سير العمل يشير إلى وكيل غير مسجل.")
    return {
        "workflow": workflow_id,
        "status": "planned",
        "tasks": [
            {**step, "status": "planned", "progress": 0, "depends_on": [steps[i - 1]["id"]] if i else []}
            for i, step in enumerate(steps)
        ],
        "approval_gate": {"required_before": "draft_approval_or_case_submission", "status": "not_requested"},
        "notice": "خطة مرتبة فقط؛ لم يبدأ OCR أو التحليل ولم تُنشأ قضية ولم تُصدر مسودة حكم.",
    }



def analyze_intake_preview(
    files: list[tuple[str, bytes, str | None]],
    extra_text: str | None = None,
    declared_case_type: str | None = None,
) -> dict[str, Any]:
    """Run the platform's existing extraction/detail/classification services.

    This preview is deliberately non-persistent: it does not create a case,
    invoke the judgment pipeline, call an LLM, or emit external events.
    """
    from app.services.intake import intake_service

    documents, warnings = intake_service.read_documents(files)
    combined = intake_service.combine_text(documents, extra_text)
    if not combined.strip():
        return {
            "status": "no_text", "documents": [
                {
                    "filename": doc.filename, "ok": doc.error is None,
                    "page_count": doc.page_count, "char_count": doc.char_count,
                    "used_ocr": doc.used_ocr, "text_quality": doc.text_quality,
                    "warnings": list(doc.warnings), "error": doc.error,
                } for doc in documents
            ],
            "warnings": warnings,
            "notice": "لم يُستخرج نص قابل للتحليل؛ لم يتم إنشاء قضية أو حفظ أي بيانات.",
            "persisted": False,
        }

    details = intake_service.extractor.extract(combined)
    classification = intake_service.classify(
        combined, declared_case_type=declared_case_type, details=details
    )
    gaps = intake_service.assess_gaps(details, classification)
    warnings.extend(details.notes)
    has_documents = bool(documents)
    has_extracted_document_text = any(getattr(doc, "text", None) for doc in documents)
    tasks = [
        {"id": "inspect", "agent": "document_examiner", "status": "completed" if has_documents else "skipped"},
        {"id": "extract", "agent": "arabic_ocr", "status": "completed" if has_extracted_document_text else "skipped"},
        {"id": "analyse", "agent": "case_analyst", "status": "completed"},
        {"id": "classify", "agent": "classification_specialist", "status": "completed"},
            {"id": "procedure", "agent": "procedure_reviewer", "status": "not_implemented"},
            {"id": "legal", "agent": "legal_researcher", "status": "not_implemented"},
            {"id": "review", "agent": "draft_reviewer", "status": "not_implemented"},
    ]
    return {
        "status": "analysis_complete",
        "workflow": "document_intake",
        "tasks": tasks,
        "documents": [
            {
                "filename": doc.filename, "ok": doc.error is None,
                "page_count": doc.page_count, "char_count": doc.char_count,
                "used_ocr": doc.used_ocr, "text_quality": doc.text_quality,
                "warnings": list(doc.warnings), "error": doc.error,
            } for doc in documents
        ],
        "extracted_details": details.model_dump(),
        "classification": classification.model_dump(),
        "required_human_review": gaps,
        "warnings": warnings,
        "text_char_count": len(combined),
        "persisted": False,
        "notice": "اكتمل استخراج النص والتحليل والتصنيف الأولي فقط. لم تُحفظ القضية ولم يُجرَ بحث قانوني أو إصدار مسودة حكم.",
    }

[executed on device: localhost (92dad667-c9b2-4601-b71d-68120924cb5a)]