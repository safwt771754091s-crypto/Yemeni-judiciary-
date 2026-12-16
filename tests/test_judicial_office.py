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

[executed on device: localhost (92dad667-c9b2-4601-b71d-68120924cb5a)]