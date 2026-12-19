"""Tests for the grounded pre-draft judicial analysis."""
from __future__ import annotations

from types import SimpleNamespace

from app.services.case_details import case_details_extractor
from app.services.intake import intake_service
from app.services.judicial_analysis import build_judicial_analysis


def test_analysis_links_screening_flags_to_source_lines():
    text = """المحكمة الابتدائية
المدعي: فاطمة علي
المدعى عليه: محمد حسن
الوقائع: امتنع عن النفقة.
الطلبات
1. إلزام المدعى عليه بالنفقة.
الدفوع
يدفع المدعى عليه بعدم الاختصاص.
وفقاً للمادة 146 من القانون المدني اليمني.
"""
    details = case_details_extractor.extract(text)
    classification = intake_service.classify(text, details=details)
    document = SimpleNamespace(
        filename="دعوى.txt",
        text=text,
        page_count=1,
        used_ocr=False,
        text_quality="high",
        pages=[SimpleNamespace(page_number=7, text=text, method="native")],
    )

    report = build_judicial_analysis(
        combined_text=f"=== مستند: دعوى.txt ===\n{text}",
        documents=[document],
        details=details,
        classification=classification,
    )

    assert report.legal_conclusion_issued is False
    assert report.evidence[0].source_ref == "دعوى.txt"
    assert any("دعوى.txt:صفحة 7:سطر" in ref for finding in report.findings for ref in finding.source_refs)
    assert report.asserted_legal_articles[0]["source_ref"].startswith("دعوى.txt:صفحة 7:سطر")
    assert any(
        "عدم الاختصاص" in finding.description and finding.source_refs
        for finding in report.findings
    )
    assert report.asserted_legal_articles
    assert report.asserted_legal_articles[0]["verification"] == "unverified"


def test_analysis_does_not_treat_missing_defence_as_admission():
    text = "المدعي: علي محمد\nالمدعى عليه: حسن أحمد\nالطلبات\nإلزامه بسداد الدين."
    details = case_details_extractor.extract(text)
    classification = intake_service.classify(text, details=details)

    report = build_judicial_analysis(
        combined_text=text,
        documents=[],
        details=details,
        classification=classification,
    )

    defence_finding = next(
        finding for finding in report.findings if finding.category == "defences"
    )
    assert "لا يعني ذلك عدم وجود دفاع" in defence_finding.description
    assert report.legal_conclusion_issued is False
    assert report.requires_human_review is True


def test_analysis_reports_missing_parties_and_claims_as_gaps():
    text = "ملف موجز\n\nبيانات غير مكتملة"
    details = case_details_extractor.extract(text)
    classification = intake_service.classify(text, details=details)

    report = build_judicial_analysis(
        combined_text=text,
        documents=[],
        details=details,
        classification=classification,
    )

    titles = {finding.title for finding in report.findings}
    assert "لم يُحدد اسم المدعي" in titles
    assert "لم يُحدد اسم المدعى عليه" in titles
    assert "طلبات الدعوى غير واضحة" in titles
    assert "وقائع الدعوى غير مستخرجة" in titles
    assert "رقم القضية غير محدد" in titles


def test_jurisdiction_screening_does_not_invent_a_lack_of_jurisdiction():
    text = "تنعقد ولاية اختصاص المحكمة الابتدائية بنظر الدعوى."
    details = case_details_extractor.extract(text)
    classification = intake_service.classify(text, details=details)
    document = SimpleNamespace(
        filename="اختصاص.txt",
        text=text,
        page_count=1,
        used_ocr=False,
        text_quality="high",
        pages=[SimpleNamespace(page_number=1, text=text, method="native")],
    )

    report = build_judicial_analysis(
        combined_text=text,
        documents=[document],
        details=details,
        classification=classification,
    )

    finding = next(
        item for item in report.findings
        if item.title == "مؤشر يستحق المراجعة: الاختصاص"
    )
    assert "اختصاص المحكمة" in finding.description
    assert "عدم اختصاص" not in finding.description
