"""Registered specialist roles for the Yemeni Judiciary agent squad.

This registry is deliberately declarative: it defines boundaries and workflow
contracts, not a claim that eight autonomous agents are already deployed.
Execution is enabled only when a role is connected to a tested service.
"""
from __future__ import annotations

from typing import Any

AGENT_ROSTER: tuple[dict[str, Any], ...] = (
    {
        "id": "chief_judicial_orchestrator",
        "name_ar": "الوكيل القضائي الرئيسي",
        "mission": "توزيع مراحل القضية، متابعة الاعتماديات، وتجميع النتائج مع حفظ مصدر كل نتيجة.",
        "inputs": ["intake_job", "agent_outputs"],
        "outputs": ["workflow_plan", "consolidated_case_file"],
        "allowed_tools": ["read_case_job", "dispatch_registered_agent", "read_agent_results"],
        "denied_tools": ["finalize_judgment", "alter_case_permissions", "delete_case_evidence"],
        "human_approval": ["submit_case", "publish_or_sign_judgment"],
        "component_modules": ["app/services/intake.py"],
        "execution_state": "orchestration_not_yet_enabled",
    },
    {
        "id": "document_intake",
        "name_ar": "وكيل استلام الوثائق",
        "mission": "التحقق من نوع الملف وحجمه وسلامته وترتيب مرفقاته وربطها بمهمة القضية.",
        "inputs": ["uploaded_files"],
        "outputs": ["validated_document_manifest"],
        "allowed_tools": ["inspect_upload_metadata", "calculate_file_hash", "quarantine_invalid_file"],
        "denied_tools": ["read_other_users_cases", "publish_document", "delete_original"],
        "human_approval": ["replace_or_remove_original_evidence"],
        "component_modules": ["app/api/v1/routes/intake.py", "app/services/document_extraction.py"],
        "execution_state": "partial_existing_pipeline",
    },
    {
        "id": "arabic_ocr",
        "name_ar": "وكيل المسح الضوئي والتعرّف العربي",
        "mission": "استخراج نص حرفي صفحة بصفحة مع تمييز المقاطع غير المقروءة وعدم اختلاق الكلمات.",
        "inputs": ["validated_document_manifest", "page_images"],
        "outputs": ["page_transcriptions", "ocr_quality_report"],
        "allowed_tools": ["render_pdf_page", "run_local_ocr", "compare_ocr_engines", "report_unreadable_page"],
        "denied_tools": ["summarize_as_verbatim", "alter_source_image", "send_case_data_to_unapproved_provider"],
        "human_approval": ["accept_low_confidence_transcription"],
        "component_modules": ["app/services/document_extraction.py", "services/local-ai/worker.py", "services/ocr/app.py"],
        "execution_state": "engines_exist_runtime_unverified",
    },
    {
        "id": "case_structuring",
        "name_ar": "وكيل تفصيل الدعوى",
        "mission": "استخراج الأطراف والصفات والوقائع والطلبات والدفوع والتواريخ والأدلة مع مواضع المصدر.",
        "inputs": ["page_transcriptions"],
        "outputs": ["structured_case_facts", "missing_fields"],
        "allowed_tools": ["extract_case_details", "normalize_arabic_dates", "flag_conflicts"],
        "denied_tools": ["invent_missing_party", "infer_unstated_fact", "rewrite_evidence"],
        "human_approval": ["resolve_conflicting_party_or_fact"],
        "component_modules": ["app/services/case_details.py"],
        "execution_state": "deterministic_component_exists",
    },
    {
        "id": "yemeni_law_classifier",
        "name_ar": "وكيل التصنيف والاختصاص اليمني",
        "mission": "اقتراح نوع الدعوى والاختصاص والقوانين المرشحة مع إظهار أسباب التصنيف ودرجة الثقة.",
        "inputs": ["structured_case_facts", "page_transcriptions"],
        "outputs": ["case_classification", "jurisdiction_candidates", "classification_warnings"],
        "allowed_tools": ["classify_case", "evaluate_jurisdiction_rules", "list_legal_candidates"],
        "denied_tools": ["make_binding_jurisdiction_decision", "suppress_criminal_indicators"],
        "human_approval": ["confirm_ambiguous_or_low_confidence_classification"],
        "component_modules": ["app/services/classification.py", "app/core/judicial_routing.py"],
        "execution_state": "deterministic_component_exists",
    },
    {
        "id": "legal_research",
        "name_ar": "وكيل البحث والاستدلال القانوني",
        "mission": "استرجاع النصوص اليمنية ذات الصلة وإظهار بيانات المصدر والسريان وحدود الثقة.",
        "inputs": ["structured_case_facts", "case_classification"],
        "outputs": ["ranked_legal_sources", "citation_candidates"],
        "allowed_tools": ["search_legal_corpus", "retrieve_article_context", "verify_citation_exists"],
        "denied_tools": ["invent_statute", "cite_unverified_external_text_as_official", "hide_adverse_authority"],
        "human_approval": ["approve_use_of_ambiguous_or_superseded_source"],
        "component_modules": ["app/services/retrieval.py", "app/services/ingestion.py"],
        "execution_state": "retrieval_component_exists",
    },
    {
        "id": "evidence_analyst",
        "name_ar": "وكيل تحليل الأدلة والدفوع",
        "mission": "ربط كل دليل بالواقعة والطلب والرد المقابل، وكشف التعارضات والفجوات دون ترجيح آلي نهائي.",
        "inputs": ["structured_case_facts", "evidence_manifest", "legal_sources"],
        "outputs": ["evidence_matrix", "contradiction_report", "proof_gaps"],
        "allowed_tools": ["build_evidence_matrix", "compare_claim_and_defence", "flag_missing_proof"],
        "denied_tools": ["alter_evidence_weight_as_final", "declare_person_guilty", "discard_exculpatory_material"],
        "human_approval": ["resolve_disputed_authenticity_or_weight"],
        "component_modules": ["app/services/evidence.py"],
        "execution_state": "component_coverage_requires_validation",
    },
    {
        "id": "judgment_drafter_and_auditor",
        "name_ar": "وكيل صياغة المسودة والتدقيق",
        "mission": "إعداد مسودة معلّلة قابلة للمراجعة، ثم تدقيق الوقائع والاستشهادات والمنطوق والتناقضات.",
        "inputs": ["structured_case_facts", "legal_sources", "evidence_matrix", "proof_gaps"],
        "outputs": ["draft_judgment", "grounding_report", "mandatory_review_items"],
        "allowed_tools": ["draft_nonbinding_judgment", "validate_citations", "check_internal_consistency"],
        "denied_tools": ["sign_judgment", "issue_enforceable_order", "auto_approve_draft"],
        "human_approval": ["all_judgment_adoption_and_signature"],
        "component_modules": ["app/services/drafting.py", "app/services/pipeline.py", "app/llm/grounding.py"],
        "execution_state": "draft_pipeline_exists_agent_review_not_yet_enabled",
    },
)

WORKFLOW_STAGES: tuple[dict[str, Any], ...] = (
    {"id": "intake", "agent": "document_intake", "depends_on": [], "gate": "file_validation"},
    {"id": "ocr", "agent": "arabic_ocr", "depends_on": ["intake"], "gate": "page_quality_and_text_presence"},
    {"id": "structure", "agent": "case_structuring", "depends_on": ["ocr"], "gate": "source_traceability"},
    {"id": "classify", "agent": "yemeni_law_classifier", "depends_on": ["structure"], "gate": "confidence_and_jurisdiction_review"},
    {"id": "research", "agent": "legal_research", "depends_on": ["classify"], "gate": "official_source_verification"},
    {"id": "evidence", "agent": "evidence_analyst", "depends_on": ["structure", "research"], "gate": "evidence_completeness"},
    {"id": "draft_audit", "agent": "judgment_drafter_and_auditor", "depends_on": ["structure", "research", "evidence"], "gate": "grounding_and_human_review"},
)


def squad_status(*, ocr_available: bool, llm_configured: bool) -> dict[str, Any]:
    """Expose honest readiness: registered role != deployed autonomous agent."""
    agents: list[dict[str, Any]] = []
    for item in AGENT_ROSTER:
        agent = dict(item)
        if item["id"] == "arabic_ocr":
            agent["runtime_dependency_ready"] = bool(ocr_available)
        elif item["id"] == "judgment_drafter_and_auditor":
            agent["runtime_dependency_ready"] = bool(llm_configured)
        else:
            agent["runtime_dependency_ready"] = True
        agent["autonomous_execution_enabled"] = False
        agents.append(agent)
    return {
        "name": "Yemeni Judiciary Agent Squad",
        "version": "0.1-foundation",
        "registered_agents": len(agents),
        "autonomous_execution_enabled": False,
        "agents": agents,
        "workflow_stages": [dict(stage) for stage in WORKFLOW_STAGES],
        "global_safety_rules": {
            "external_llm_required": False,
            "unapproved_external_document_transfer": False,
            "final_judgment_authority": False,
            "automatic_case_submission": False,
            "source_traceability_required": True,
            "human_review_required_for_low_confidence": True,
            "human_approval_required_for_judgment_adoption": True,
            "production_and_database_mutations": "disabled_without_explicit_approval",
        },
    }
