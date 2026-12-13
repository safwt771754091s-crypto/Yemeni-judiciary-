from app.services.case_details import CaseDetailsExtractor


def test_representative_and_pleadings_are_kept_in_their_own_sections():
    text = """
المدعي: ناصر القباطي
المدعى عليه: فهد الصلاحي
وكيلة المدعي المحامية أمل عبدالرحمن
الطلبات:
1. فسخ عقد بيع الأرض ورد مبلغ العشرين مليون ريال المدفوع.
مذكرة الدفاع:
يطلب المدعى عليه رفض الفسخ وندب خبير لتحديد قابلية التسجيل.
تعقيب المدعي:
يطلب المدعي إحضار أصل ملف القيد وتحديد تاريخ علم البائع.
"""
    details = CaseDetailsExtractor().extract(text)

    assert details.plaintiff_name == "ناصر القباطي"
    assert details.defendant_name == "فهد الصلاحي"
    assert details.plaintiff_representative == "أمل عبدالرحمن"
    assert any("فسخ عقد بيع الأرض" in item for item in details.claims)
    assert all("مذكرة الدفاع" not in item for item in details.claims)
    assert details.defences
    assert any("رفض الفسخ" in item for item in details.defences)
    assert all("تعقيب المدعي" not in item for item in details.defences)



def test_flattened_ocr_does_not_merge_claims_defence_and_reply():
    text = (
        "المدعي: ناصر القباطي المدعى عليه: فهد الصلاحي "
        "وكيلة المدعي المحامية أمل عبدالرحمن "
        "الطلبات: فسخ عقد بيع الأرض ورد عشرين مليون ريال. "
        "مذكرة الدفاع تطلب رفض الفسخ وندب خبير لتحديد قابلية التسجيل. "
        "تعقيب المدعي يطلب إحضار أصل ملف القيد وتحديد تاريخ علم البائع."
    )
    details = CaseDetailsExtractor().extract(text)

    assert details.plaintiff_name == "ناصر القباطي"
    assert details.defendant_name == "فهد الصلاحي"
    assert details.plaintiff_representative == "أمل عبدالرحمن"
    assert any("فسخ عقد بيع الأرض" in item for item in details.claims)
    assert all("رفض الفسخ" not in item for item in details.claims)
    assert any("رفض الفسخ" in item for item in details.defences)
    assert all("إحضار أصل ملف القيد" not in item for item in details.defences)


def test_conflicting_written_and_numeric_amount_is_not_auto_selected():
    text = (
        "موضوع الدعوى: فسخ عقد بيع. قيمة العقد 28,000,000 ريال "
        "والمبلغ كتابة خمسة ملايين ريال."
    )
    details = CaseDetailsExtractor().extract(text)

    assert details.claim_value is None
    assert any("متعارضة" in note for note in details.notes)
