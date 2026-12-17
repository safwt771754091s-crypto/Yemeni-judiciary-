"""Contract tests for the first Judicial AI Office slice."""
from __future__ import annotations

from app.services.judicial_office import AGENTS, office_status, workflow_plan


def test_office_registry_has_unique_ids_and_human_authority_boundaries():
    ids = [agent["id"] for agent in AGENTS]
    assert len(ids) == len(set(ids))
    status = office_status()
    assert status["office"] == "مكتب القاضي الذكي"
    assert status["safety"]["automatic_judgment"] is False
    assert status["safety"]["human_review_required"] is True
    assert all(agent["authority"] != "judgment_authority" for agent in AGENTS)


def test_document_intake_plan_is_ordered_and_does_not_claim_execution():
    plan = workflow_plan("document_intake")
    tasks = plan["tasks"]
    assert plan["status"] == "planned"
    assert len(tasks) == 7
    assert tasks[0]["depends_on"] == []
    assert tasks[1]["depends_on"] == [tasks[0]["id"]]
    assert tasks[-1]["status"] == "planned"
    assert all(task["progress"] == 0 for task in tasks)
    assert "لم يبدأ OCR" in plan["notice"]


def test_unknown_workflow_is_rejected():
    try:
        workflow_plan("deploy_production")
    except ValueError as exc:
        assert "غير معروف" in str(exc)
    else:
        raise AssertionError("unknown workflows must be rejected")



def test_intake_preview_uses_existing_services_without_persisting(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace

    from app.services import judicial_office

    details = SimpleNamespace(
        notes=["راجع اسم الخصم"],
        model_dump=lambda: {"plaintiff_name": "أحمد", "defendant_name": None},
    )
    classification = SimpleNamespace(
        model_dump=lambda: {"case_type": "مدني", "confidence": 0.8}
    )
    document = SimpleNamespace(
        filename="case.txt", error=None, page_count=1, char_count=80,
        used_ocr=False, text_quality="high", warnings=[], text="نص المستند",
    )
    fake_intake = SimpleNamespace(
        read_documents=lambda files: ([document], []),
        combine_text=lambda docs, extra: "نص الدعوى",
        extractor=SimpleNamespace(extract=lambda text: details),
        classify=lambda text, **kwargs: classification,
        assess_gaps=lambda d, c: ["اسم المدعى عليه"],
    )
    module = ModuleType("app.services.intake")
    module.intake_service = fake_intake
    monkeypatch.setitem(sys.modules, "app.services.intake", module)

    result = judicial_office.analyze_intake_preview([("case.txt", b"data", "text/plain")])

    assert result["status"] == "analysis_complete"
    assert result["persisted"] is False
    assert result["extracted_details"]["plaintiff_name"] == "أحمد"
    assert result["required_human_review"] == ["اسم المدعى عليه"]
    assert [task["status"] for task in result["tasks"]][-3:] == [
        "not_implemented", "not_implemented", "not_implemented"
    ]


def test_intake_preview_reports_empty_extraction_without_analysis(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace

    from app.services import judicial_office

    document = SimpleNamespace(
        filename="scan.pdf", error="لا يمكن استخراج النص", page_count=2,
        char_count=0, used_ocr=True, text_quality="low", warnings=[],
    )
    fake_intake = SimpleNamespace(
        read_documents=lambda files: ([document], ["OCR لم ينتج نصاً"]),
        combine_text=lambda docs, extra: "",
    )
    module = ModuleType("app.services.intake")
    module.intake_service = fake_intake
    monkeypatch.setitem(sys.modules, "app.services.intake", module)

    result = judicial_office.analyze_intake_preview([("scan.pdf", b"pdf", "application/pdf")])

    assert result["status"] == "no_text"
    assert result["persisted"] is False
    assert result["documents"][0]["used_ocr"] is True
    assert "لم يتم إنشاء قضية" in result["notice"]



def test_intake_preview_text_only_does_not_claim_document_ocr(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace

    from app.services import judicial_office

    details = SimpleNamespace(notes=[], model_dump=lambda: {"subject_matter": "مطالبة"})
    classification = SimpleNamespace(model_dump=lambda: {"case_type": "مدني"})
    fake_intake = SimpleNamespace(
        read_documents=lambda files: ([], []),
        combine_text=lambda docs, extra: extra or "",
        extractor=SimpleNamespace(extract=lambda text: details),
        classify=lambda text, **kwargs: classification,
        assess_gaps=lambda d, c: [],
    )
    module = ModuleType("app.services.intake")
    module.intake_service = fake_intake
    monkeypatch.setitem(sys.modules, "app.services.intake", module)

    result = judicial_office.analyze_intake_preview([], extra_text="نص الدعوى")

    assert result["status"] == "analysis_complete"
    assert result["tasks"][0]["status"] == "skipped"
    assert result["tasks"][1]["status"] == "skipped"
    assert result["tasks"][2]["status"] == "completed"
    assert result["persisted"] is False


async def test_in_process_executor_runs_procedure_and_legal_agents_without_persistence(monkeypatch):
    from types import SimpleNamespace

    from app.services import judicial_office

    monkeypatch.setattr(
        judicial_office,
        "analyze_intake_preview",
        lambda files, extra_text, declared_case_type: {
            "status": "analysis_complete",
            "documents": [{"filename": "case.pdf", "used_ocr": True}],
            "extracted_details": {
                "case_number": None,
                "court_name": "المحكمة الابتدائية",
                "plaintiff_name": "أحمد",
                "defendant_name": "محمد",
                "subject_matter": "مطالبة بدين",
                "facts_summary": "عقد وامتناع عن السداد",
                "claims": ["إلزام بالسداد"],
                "defences": [],
                "legal_basis": [],
            },
            "classification": {
                "case_type": "مدني",
                "requires_review": False,
                "criminal_flag": False,
            },
            "warnings": [],
            "persisted": False,
        },
    )

    async def fake_retrieve_for_case(**kwargs):
        assert kwargs["case_type"] == "مدني"
        return ([SimpleNamespace(model_dump=lambda **kw: {"article_number": "10"})], [])

    monkeypatch.setattr(
        "app.services.retrieval.retrieval_service.retrieve_for_case",
        fake_retrieve_for_case,
    )

    result = await judicial_office.execute_intake_agents(
        [("case.pdf", b"pdf", "application/pdf")]
    )

    assert result["mode"] == "analysis_only"
    assert result["persisted"] is False
    assert result["legal_research"] == [{"article_number": "10"}]
    assert result["tasks"][4]["status"] == "completed"
    assert result["tasks"][5]["result_count"] == 1
    assert result["tasks"][6]["status"] == "blocked_no_draft"


async def test_in_process_executor_blocks_downstream_agents_when_ocr_returns_no_text(monkeypatch):
    from app.services import judicial_office

    monkeypatch.setattr(
        judicial_office,
        "analyze_intake_preview",
        lambda files, extra_text, declared_case_type: {
            "status": "no_text",
            "documents": [{"filename": "scan.pdf", "used_ocr": True}],
            "persisted": False,
        },
    )

    result = await judicial_office.execute_intake_agents(
        [("scan.pdf", b"pdf", "application/pdf")]
    )

    assert result["status"] == "no_text"
    assert result["persisted"] is False
    assert result["tasks"][1]["status"] == "failed_or_empty"
    assert all(task["status"] == "blocked" for task in result["tasks"][2:6])
    assert result["tasks"][6]["status"] == "blocked_no_draft"


async def test_in_process_executor_bounds_legal_retrieval_timeout(monkeypatch):
    import asyncio

    from app.core.config import settings
    from app.services import judicial_office

    monkeypatch.setattr(settings, "judicial_office_retrieval_timeout_seconds", 0.01)
    monkeypatch.setattr(
        judicial_office,
        "analyze_intake_preview",
        lambda files, extra_text, declared_case_type: {
            "status": "analysis_complete",
            "documents": [],
            "extracted_details": {
                "subject_matter": "مطالبة بدين",
                "facts_summary": "امتناع عن السداد",
                "claims": "إلزام بالسداد",
                "defences": "إنكار المديونية",
                "legal_basis": "المادة 10",
            },
            "classification": {"case_type": "مدني"},
            "warnings": [],
            "persisted": False,
        },
    )

    async def slow_retrieval(**kwargs):
        await asyncio.sleep(0.05)
        return ([], [])

    monkeypatch.setattr(
        "app.services.retrieval.retrieval_service.retrieve_for_case",
        slow_retrieval,
    )

    result = await judicial_office.execute_intake_agents([])

    assert result["persisted"] is False
    assert result["legal_research"] == []
    assert result["tasks"][5]["status"] == "warning"
    assert any("انتهت المهلة" in warning for warning in result["warnings"])
