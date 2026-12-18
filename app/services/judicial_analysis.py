"""Grounded, deterministic pre-draft judicial analysis.

This module does not decide the case or opine that a legal defect exists.
It inventories source-backed material and raises review prompts only.
Every extracted item points to a source filename and line number.
"""
# ruff: noqa: I001
from __future__ import annotations

import re
from typing import Any

from app.schemas.intake import (
    AnalysisEvidence,
    AnalysisFinding,
    JudicialAnalysisOut,
)
from app.services.case_details import ExtractedDetails
from app.services.classification import ClassificationResult


_DATE_RE = re.compile(
    r"(?<![0-9٠-٩])([0-9٠-٩]{1,2}[/-][0-9٠-٩]{1,2}[/-][0-9٠-٩]{2,4}|"
    r"[0-9٠-٩]{1,2}\s+(?:يناير|فبراير|مارس|أبريل|ابريل|مايو|يونيو|يوليو|"
    r"أغسطس|اغسطس|سبتمبر|أكتوبر|اكتوبر|نوفمبر|ديسمبر)\s+[0-9٠-٩]{2,4})"
)
_ARTICLE_RE = re.compile(r"(?:المادة|المواد|مادة)\s*([0-9٠-٩]{1,5})")
_ISSUE_TERMS = (
    ("الاختصاص", ("عدم اختصاص", "عدم الاختصاص", "بعدم الاختصاص", "اختصاص المحكمة")),
    ("الصفة", ("انعدام الصفة", "عدم الصفة")),
    ("المصلحة", ("انتفاء المصلحة", "انعدام المصلحة")),
    ("التقادم أو المواعيد", ("التقادم", "سقوط الحق", "فوات الميعاد")),
    ("البطلان الإجرائي", ("بطلان الإعلان", "بطلان الإجراءات", "بطلان التكليف")),
    ("الإثبات", ("عبء الإثبات", "عبء الاثبات", "إنكار التوقيع", "انكار التوقيع")),
)


def _line_ref(filename: str, line_number: int) -> str:
    return f"{filename}:سطر {line_number}"


def build_judicial_analysis(
    *,
    combined_text: str,
    documents: list[Any],
    details: ExtractedDetails,
    classification: ClassificationResult,
) -> JudicialAnalysisOut:
    """Build a source-linked analysis inventory; never assert legal conclusions."""
    findings: list[AnalysisFinding] = []
    evidence: list[AnalysisEvidence] = []
    timeline: list[dict[str, str]] = []
    asserted_articles: list[dict[str, str]] = []

    for document in documents:
        source_text = document.text or ""
        if not source_text:
            findings.append(AnalysisFinding(
                category="evidence", severity="warning",
                title="تعذر فحص محتوى المستند",
                description="لم يتوفر نص مستخرج يمكن تحليله؛ يلزم فحص النسخة الأصلية أو إعادة OCR.",
                source_refs=[document.filename],
                status="needs_verification",
            ))
            continue
        evidence.append(AnalysisEvidence(
            title=document.filename,
            source_ref=document.filename,
            extracted_text_available=True,
            page_count=document.page_count,
            ocr_used=document.used_ocr,
            text_quality=document.text_quality,
            note="وجود المستند أو نصه لا يثبت وحده صحته أو حجيته أو صحة مضمونه.",
        ))

    # Scan each extracted page independently so every date, cited article and
    # procedural indicator points to the original filename and page number.
    # User-pasted text is kept distinct from uploaded documentary sources.
    source_pages: list[tuple[str, int | None, str]] = []
    for document in documents:
        pages = getattr(document, "pages", None) or []
        if pages:
            for page in pages:
                page_number = getattr(page, "page_number", getattr(page, "number", None))
                page_text = getattr(page, "text", "") or ""
                if page_text.strip():
                    source_pages.append((document.filename, page_number, page_text))
        elif (document.text or "").strip():
            source_pages.append((document.filename, None, document.text or ""))
    known_text = "\\n".join(text for _, _, text in source_pages)
    if not source_pages and combined_text.strip():
        source_pages.append(("النص المقدم", None, combined_text))
    for filename, page_number, page_text in source_pages:
        for number, line in enumerate(page_text.splitlines(), start=1):
            cleaned = line.strip()
            if not cleaned:
                continue
            source_ref = (
                f"{filename}:صفحة {page_number}:سطر {number}"
                if page_number is not None
                else f"{filename}:سطر {number}"
            )
            for match in _DATE_RE.finditer(cleaned):
                timeline.append({
                    "date_as_written": match.group(1),
                    "event_text": cleaned[:500],
                    "source_ref": source_ref,
                })
            for match in _ARTICLE_RE.finditer(cleaned):
                item = {
                    "article_as_written": match.group(1),
                    "context": cleaned[:500],
                    "source_ref": source_ref,
                    "verification": "unverified",
                }
                if item not in asserted_articles:
                    asserted_articles.append(item)
            for category, terms in _ISSUE_TERMS:
                matched = [term for term in terms if term in cleaned]
                if matched:
                    displayed_terms = ["عدم اختصاص"] if category == "الاختصاص" else matched
                    findings.append(AnalysisFinding(
                        category="procedural_screening" if category != "الإثبات" else "evidence",
                        severity="info",
                        title=f"مؤشر يستحق المراجعة: {category}",
                        description=(
                            "وردت العبارة التالية في الملف؛ هذا مؤشر للفحص وليس إثباتاً "
                            "لوجود دفع صحيح أو عيب قانوني: " + "، ".join(displayed_terms)
                        ),
                        source_refs=[source_ref],
                        status="requires_legal_review",
                    ))

    if not details.plaintiff_name:
        findings.append(AnalysisFinding(
            category="parties", severity="warning", title="لم يُحدد اسم المدعي",
            description="لم يتمكن الاستخراج من تحديد اسم المدعي بصورة موثوقة.",
            source_refs=[], status="missing_information",
        ))
    if not details.defendant_name:
        findings.append(AnalysisFinding(
            category="parties", severity="warning", title="لم يُحدد اسم المدعى عليه",
            description="لم يتمكن الاستخراج من تحديد اسم المدعى عليه بصورة موثوقة.",
            source_refs=[], status="missing_information",
        ))
    if not details.claims:
        findings.append(AnalysisFinding(
            category="claims", severity="warning", title="طلبات الدعوى غير واضحة",
            description="لم تُستخرج طلبات محددة؛ يجب الرجوع إلى صحيفة الدعوى.",
            source_refs=[], status="missing_information",
        ))
    if not details.facts_summary:
        findings.append(AnalysisFinding(
            category="facts", severity="warning", title="وقائع الدعوى غير مستخرجة",
            description="لم تُستخرج خلاصة وقائع كافية؛ لا يجوز إعداد مسودة حكم قبل مراجعة الوقائع من المستندات الأصلية.",
            source_refs=[], status="missing_information",
        ))
    if not details.case_number:
        findings.append(AnalysisFinding(
            category="case_metadata", severity="warning", title="رقم القضية غير محدد",
            description="لم يُستخرج رقم القضية؛ يلزم التحقق منه من سجل المحكمة أو صحيفة الدعوى.",
            source_refs=[], status="missing_information",
        ))
    if details.claims and not details.defences:
        findings.append(AnalysisFinding(
            category="defences", severity="warning", title="لم تُعثر على دفوع أو ردود",
            description="لا يعني ذلك عدم وجود دفاع؛ قد تكون مذكرة الرد غير مرفقة أو لم ينجح OCR في قراءتها.",
            source_refs=[], status="missing_information",
        ))
    if classification.requires_review:
        findings.append(AnalysisFinding(
            category="classification", severity="warning", title="تصنيف الدعوى يحتاج مراجعة",
            description=f"التصنيف المقترح «{classification.case_type}» بثقة {classification.confidence:.2f}.",
            source_refs=[], status="requires_human_review",
        ))
    if not evidence:
        findings.append(AnalysisFinding(
            category="evidence", severity="warning", title="لا توجد أدلة مقروءة في المدخلات",
            description="لم يتوفر نص مستخرج من مستندات مرفقة؛ لا يمكن تقييم الأدلة من النص وحده.",
            source_refs=[], status="missing_information",
        ))

    # Preserve order while avoiding duplicate prompts from repeated OCR lines.
    unique: list[AnalysisFinding] = []
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    for item in findings:
        key = (item.category, item.title, tuple(item.source_refs))
        if key not in seen:
            seen.add(key)
            unique.append(item)

    return JudicialAnalysisOut(
        summary="تحليل أولي آلي للمحتوى المتاح؛ لا يمثل رأياً قضائياً أو حكماً في حجية الأدلة.",
        parties={
            "plaintiff": details.plaintiff_name,
            "defendant": details.defendant_name,
            "plaintiff_representative": details.plaintiff_representative,
            "defendant_representative": details.defendant_representative,
        },
        claims=list(details.claims),
        defences=list(details.defences),
        facts_summary=details.facts_summary,
        timeline=timeline[:100],
        evidence=evidence,
        asserted_legal_articles=asserted_articles[:100],
        findings=unique,
        unresolved_questions=[
            "هل أُرفقت جميع مذكرات ودفوع الأطراف؟",
            "هل النسخ المقدمة مطابقة للأصول ويمكن التحقق من مصدرها؟",
            "هل تم التحقق من النصوص القانونية النافذة وتعديلاتها من مصدر رسمي؟",
        ],
        classification_confidence=classification.confidence,
        requires_human_review=bool(unique) or classification.requires_review,
        legal_conclusion_issued=False,
    )
