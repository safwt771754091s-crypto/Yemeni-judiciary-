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
        "mode": "in_process_agent_executor",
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
        "execution": {"engine": "python_in_process", "external_orchestrator_required": False, "analysis_preview": True, "durable_background_jobs": False},
        "notice": "الوكلاء ينفذون مهام التحليل والمعالجة المتاحة داخل الخادم؛ المهام الخلفية الدائمة غير مفعلة بعد وتتطلب تخزين ملفات وجدولة موثوقة.",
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


async def execute_intake_agents(
    files: list[tuple[str, bytes, str | None]],
    extra_text: str | None = None,
    declared_case_type: str | None = None,
) -> dict[str, Any]:
    """Execute the non-persistent intake agents and legal retrieval in-process.

    This is an analysis workflow, not a case submission: it never writes case
    records or creates a judgment. The final-draft reviewer is explicitly
    blocked until a real draft exists in the authenticated case pipeline.
    """
    import asyncio
    import time

    from starlette.concurrency import run_in_threadpool

    from app.core.config import settings
    from app.services.retrieval import retrieval_service

    started = time.perf_counter()
    result = await run_in_threadpool(
        analyze_intake_preview, files, extra_text, declared_case_type
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

    if result.get("status") != "analysis_complete":
        result["office"] = "مكتب القاضي الذكي"
        result["mode"] = "analysis_only"
        result["tasks"] = [
            {"id": "inspect", "agent": "document_examiner", "status": "completed"},
            {"id": "extract", "agent": "arabic_ocr", "status": "failed_or_empty"},
            {"id": "analyse", "agent": "case_analyst", "status": "blocked"},
            {"id": "classify", "agent": "classification_specialist", "status": "blocked"},
            {"id": "procedure", "agent": "procedure_reviewer", "status": "blocked"},
            {"id": "legal", "agent": "legal_researcher", "status": "blocked"},
            {"id": "review", "agent": "draft_reviewer", "status": "blocked_no_draft"},
        ]
        result["processing_ms"] = elapsed_ms
        return result

    details = result.get("extracted_details") or {}
    classification = result.get("classification") or {}
    procedure_findings: list[str] = []
    for field, label in (
        ("case_number", "رقم القضية"),
        ("court_name", "المحكمة"),
        ("plaintiff_name", "اسم المدعي"),
        ("defendant_name", "اسم المدعى عليه"),
        ("subject_matter", "موضوع الدعوى"),
    ):
        if not details.get(field):
            procedure_findings.append(f"لم يُستخرج {label}؛ يلزم التحقق من أصل الملف.")
    if classification.get("requires_review"):
        procedure_findings.append("درجة ثقة التصنيف تستلزم مراجعة بشرية.")
    if classification.get("criminal_flag") and classification.get("case_type") != "جنائي":
        procedure_findings.append("ظهرت مؤشرات جنائية مع تصنيف غير جنائي؛ يلزم فحص الاختصاص.")

    def _as_items(value: Any) -> list[Any]:
        if value is None:
            return []
        if isinstance(value, (list, tuple, set)):
            return list(value)
        return [value]

    claims = _as_items(details.get("claims"))
    defences = _as_items(details.get("defences"))
    legal_basis = _as_items(details.get("legal_basis"))
    query_parts = [
        str(details.get("subject_matter") or ""),
        str(details.get("facts_summary") or ""),
        " ".join(str(x) for x in claims[:5]),
        " ".join(str(x) for x in defences[:5]),
    ]
    legal_query = " ".join(part for part in query_parts if part).strip()
    legal_results: list[dict[str, Any]] = []
    legal_warnings: list[str] = []
    if len(legal_query) >= 3:
        try:
            articles, retrieval_warnings = await asyncio.wait_for(
                retrieval_service.retrieve_for_case(
                    case={
                        "case_type": classification.get("case_type"),
                        "subject_matter": details.get("subject_matter"),
                        "facts_summary": details.get("facts_summary"),
                        "plaintiff_claims": claims,
                        "defendant_responses": defences,
                        "legal_basis": legal_basis,
                    },
                    top_k=8,
                    case_type=classification.get("case_type"),
                ),
                timeout=settings.judicial_office_retrieval_timeout_seconds,
            )
            legal_results = [item.model_dump(mode="json") for item in articles]
            legal_warnings = list(retrieval_warnings)
        except asyncio.TimeoutError:
            legal_warnings.append(
                "انتهت المهلة المحددة للبحث القانوني؛ احتُفظ بنتائج استخراج الدعوى دون إحالات قانونية."
            )
        except Exception:
            # Retrieval failure is visible and does not invalidate extracted facts.
            legal_warnings.append("تعذر استرجاع المواد القانونية في هذه المحاولة؛ لم تُنشأ إحالات قانونية تخمينية.")

    result["office"] = "مكتب القاضي الذكي"
    result["mode"] = "analysis_only"
    result["tasks"] = [
        {"id": "inspect", "agent": "document_examiner", "status": "completed"},
        {"id": "extract", "agent": "arabic_ocr", "status": "completed" if any(d.get("used_ocr") for d in result.get("documents", [])) else "completed_or_text_layer"},
        {"id": "analyse", "agent": "case_analyst", "status": "completed"},
        {"id": "classify", "agent": "classification_specialist", "status": "completed"},
        {"id": "procedure", "agent": "procedure_reviewer", "status": "completed", "findings": procedure_findings},
        {"id": "legal", "agent": "legal_researcher", "status": "completed" if legal_results else "warning", "result_count": len(legal_results), "warnings": legal_warnings},
        {"id": "review", "agent": "draft_reviewer", "status": "blocked_no_draft", "reason": "هذه معاينة تحليلية بلا مسودة حكم؛ تتم مراجعة المسودة بعد توليدها عبر مسار القضية المعتمد."},
    ]
    result["legal_research"] = legal_results
    result["procedure_review"] = {"findings": procedure_findings, "requires_human_review": bool(procedure_findings)}
    result["warnings"] = list(result.get("warnings") or []) + legal_warnings
    result["processing_ms"] = round((time.perf_counter() - started) * 1000, 2)
    result["persisted"] = False
    result["notice"] = "نُفذت مهام الفحص والاستخراج والتحليل والتصنيف والمراجعة الإجرائية والبحث القانوني داخل المنصة. لم تُنشأ قضية أو مسودة حكم؛ اعتماد النتائج يتطلب مراجعة بشرية."
    return result
