"""Judicial routing: the dimensions a single case-type label cannot carry.

The platform used to store one label per case. A commercial claim for the price
of delivered building materials was therefore unrepresentable once the filing
also mentioned "تنفيذ" — the ordinary Arabic word for performing a contract —
and the file was routed to an enforcement department. These tests pin the fix:
the substantive branch, the court level, the procedural stage and the nature of
the request are decided independently.
"""
from __future__ import annotations

import pytest

from app.core.judicial_routing import (
    build_routing,
    detect_court_level,
    detect_request_nature,
    detect_stage,
)

SUPPLY_CONTRACT = """المحكمة الابتدائية التجارية بأمانة العاصمة
الدعوى رقم 001/2026
المدعي: شركة النور لتجارة مواد البناء
المدعى عليه: مؤسسة البناء الحديث للمقاولات

الموضوع: مطالبة بمبلغ مالي ناشئة عن عقد توريد مواد بناء

الوقائع:
بموجب عقد توريد مواد بناء مبرم بين الطرفين، التزم المدعى عليه بتوريد مواد بناء
بقيمة 12,000,000 ريال، وقد أوفى المدعي بالتزاماته ولم ينفذ المدعى عليه التزامه
بدفع كامل الثمن. تنفيذ العقد واجب على الطرفين وفقاً للقانون.

الطلبات:
1. إلزام المدعى عليه بدفع مبلغ 9,000,000 ريال.
"""

ENFORCEMENT_REQUEST = """طلب تنفيذ حكم
المحكمة الابتدائية بأمانة العاصمة - دائرة التنفيذ
إلى قاضي التنفيذ: نطلب تنفيذ الحكم الصادر في الدعوى 55/2025 بموجب سند تنفيذي،
وحجز أموال المدعى عليه وبيعها بالمزاد العلني.
"""


class TestRequestNature:
    def test_contract_performance_is_not_an_enforcement_request(self):
        """The word "تنفيذ" alone must never open an enforcement file."""
        nature, hits = detect_request_nature(
            "لم ينفذ المدعى عليه التزامه، وتنفيذ العقد واجب على الطرفين."
        )
        assert nature == "موضوع"
        assert hits == []

    def test_supply_claim_stays_a_substantive_claim(self):
        nature, _ = detect_request_nature(SUPPLY_CONTRACT)
        assert nature == "موضوع"

    @pytest.mark.parametrize(
        "term",
        ["طلب تنفيذ", "سند تنفيذي", "قاضي التنفيذ", "دائرة التنفيذ", "حجز أموال", "بيع بالمزاد"],
    )
    def test_enforcement_act_opens_an_enforcement_file(self, term):
        nature, hits = detect_request_nature(f"نطلب {term} في مواجهة المدعى عليه.")
        assert nature == "تنفيذ"
        assert hits

    def test_real_enforcement_filing(self):
        nature, _ = detect_request_nature(ENFORCEMENT_REQUEST)
        assert nature == "تنفيذ"

    def test_urgent_application_is_distinguished(self):
        nature, _ = detect_request_nature("نلتمس الأمر على عريضة بمنع السفر على وجه السرعة.")
        assert nature == "مستعجل"

    def test_declared_nature_overrides_detection(self):
        routing = build_routing("نص بلا مؤشرات.", "مدني", declared_request_nature="تنفيذ")
        assert routing.request_nature == "تنفيذ"


class TestCourtLevel:
    @pytest.mark.parametrize(
        ("text", "level"),
        [
            ("المحكمة الابتدائية التجارية بأمانة العاصمة", "ابتدائي"),
            ("محكمة استئناف محافظة صنعاء", "استئناف"),
            ("الدائرة الاستئنافية الثانية", "استئناف"),
            ("المحكمة العليا - الدائرة المدنية", "عليا"),
            ("لا يوجد ذكر للمحكمة هنا.", ""),
        ],
    )
    def test_detects_degree_of_litigation(self, text, level):
        assert detect_court_level(text)[0] == level

    def test_appeal_wins_over_the_generic_word_court(self):
        """An appeal court is also "a court"; specificity must win."""
        level, _ = detect_court_level("محكمة استئناف أمانة العاصمة")
        assert level == "استئناف"


class TestProceduralStage:
    @pytest.mark.parametrize(
        ("text", "stage"),
        [
            ("تم قيد القيد في سجل المحكمة.", "filing"),
            ("جرى تبادل المذكرات بين الطرفين.", "pleadings"),
            ("حُجزت الدعوى للحكم بعد المرافعة.", "hearing"),
            ("الدعوى في المداولة.", "deliberation"),
            ("لا مؤشرات على المرحلة.", ""),
        ],
    )
    def test_detects_stage(self, text, stage):
        assert detect_stage(text)[0] == stage


class TestRoutingAssembly:
    def test_supply_claim_keeps_its_commercial_type_and_adds_dimensions(self):
        routing = build_routing(
            SUPPLY_CONTRACT, "تجاري", subject_matter="مطالبة بثمن مواد بناء"
        )
        assert routing.case_type == "تجاري"
        assert routing.request_nature == "موضوع"
        assert routing.court_level == "ابتدائي"
        assert routing.subject_matter == "مطالبة بثمن مواد بناء"

    def test_enforcement_request_on_a_commercial_claim_keeps_both_facts(self):
        """The file goes to enforcement *and* the commercial law still applies."""
        text = SUPPLY_CONTRACT + "\nنطلب تنفيذ الحكم السابق بسند تنفيذي.\n"
        routing = build_routing(text, "تجاري")
        assert routing.request_nature == "تنفيذ"
        assert routing.case_type == "تجاري"
        assert routing.notes, "the split must be explained to the reviewer"

    def test_dump_is_json_ready(self):
        payload = build_routing(SUPPLY_CONTRACT, "تجاري").model_dump()
        assert payload["case_type"] == "تجاري"
        assert payload["court_level_label"] == "محكمة ابتدائية"
        assert isinstance(payload["signals"], dict)
