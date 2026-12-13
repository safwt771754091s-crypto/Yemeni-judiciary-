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
