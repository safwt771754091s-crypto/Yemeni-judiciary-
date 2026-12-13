"""Deterministic extraction of case components (تفصيل الدعوى) from raw text.

A judge does not want to retype a filing into a form. Given the text of a
lawsuit - typed, OCR-ed, or pasted - this module recovers the structural parts:

* parties (المدعي، المدعى عليه) and their representatives
* court, circuit, case number, hearing date
* the subject matter (موضوع الدعوى) and the claim value (قيمة الدعوى)
* the claims (الطلبات) and the defences (الدفوع)
* the narrative of facts (الوقائع)
* the statutory articles each side relied on (الأسانيد القانونية)

Everything here is deterministic and traceable to a span of the source text.
The LLM is used afterwards only to *enrich* what these patterns found - to write
a clean claim description or split a run-on paragraph - and its output is always
cross-checked against this baseline. A pattern miss degrades to "not found",
which the reviewer sees; a hallucination would silently invent a party, which is
why the deterministic layer is the spine and the model is the flesh.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.legal_lexicon import (
    CASE_NUMBER_PATTERNS,
    CLAIM_MARKERS,
    COURT_PATTERNS,
    DEFENCE_MARKERS,
    DEFENDANT_PATTERNS,
    FACTS_MARKERS,
    LEGAL_BASIS_PATTERNS,
    PLAINTIFF_PATTERNS,
    SUBJECT_PATTERNS,
)
from app.core.logging import get_logger
from app.core.text_utils import normalize_arabic, to_western_digits

logger = get_logger(__name__)

#: Amounts in Yemeni filings, with the currency that usually follows.
_AMOUNT_RE = re.compile(r"([0-9\u0660-\u0669][0-9\u0660-\u0669,\.]{2,})")
_CURRENCY_WORDS: dict[str, str] = {
    "ريال": "YER",
    "دولار": "USD",
    "سعودي": "SAR",
    "درهم": "AED",
}
#: Words that show a figure is money rather than a date, year or case number.
_MONEY_MARKERS: tuple[str, ...] = (
    "ريال", "دولار", "درهم", "مبلغ", "قيمة", "ثمن", "دين", "أجر", "اجر", "نفقة",
    "تعويض", "مكافأة", "مكافاه", "أتعاب", "اتعاب", "مستحقات", "بدل", "إيجار", "ايجار",
    "قرض", "مهر", "صداق", "دية", "غرامة", "خسارة", "أرباح", "ارباح", "رأس المال",
)
#: Words that show a figure is a date, year or reference number, not money.
_REFERENCE_MARKERS: tuple[str, ...] = (
    "رقم", "بتاريخ", "سنة", "لعام", "لعام", "هجرية", "ميلادية", "المادة", "المواد",
    "صفحة", "هاتف", "بطاقة", "سجل", "هوية",
)
#: Multipliers used in Arabic legal prose ("خمسة ملايين ريال").
_MULTIPLIERS: dict[str, int] = {
    "ألف": 1_000, "الف": 1_000, "آلاف": 1_000, "الاف": 1_000,
    "مليون": 1_000_000, "ملايين": 1_000_000, "مليار": 1_000_000_000,
}
_ARABIC_NUMBER_WORDS: dict[str, int] = {
    "خمس": 5, "خمسه": 5, "أربع": 4, "اربع": 4, "أربعه": 4,
    "ثلاث": 3, "ثلاثه": 3, "ست": 6, "سته": 6, "سبع": 7, "سبعه": 7,
    "ثمان": 8, "ثمانيه": 8, "تسع": 9, "تسعه": 9, "عشر": 10, "عشره": 10,
    "عشرين": 20, "ثلاثين": 30, "اربعين": 40, "خمسين": 50, "ستين": 60,
    "مائه": 100, "مئه": 100, "مائتين": 200, "مئتين": 200,
}
#: Numeric dates are matched first and separately: a written date alternative
#: ("بتاريخ ...") is prone to swallowing the following sentence, because Arabic
#: words are separated by spaces and any word may end in a date-like letter.
_NUMERIC_DATE_RE = re.compile(
    r"([0-9\u0660-\u0669]{1,4}\s*/\s*[0-9\u0660-\u0669]{1,2}\s*/\s*[0-9\u0660-\u0669]{2,4})"
)
_WRITTEN_DATE_RE = re.compile(
    r"(?:يوم|بتاريخ)\s+([0-9\u0660-\u0669]{1,2}\s+[\u0621-\u064A]{3,15}\s+"
    r"[0-9\u0660-\u0669]{2,4}\s*(?:هـ|هجرية|ميلادية|م))"
)
_REPRESENTATIVE_RE = re.compile(
    r"(?:وكيل|وكيلة|محامي|محامية)\s+(?:المدعي|المدعية|المدعى\s*عليه|مدعي|مدعى\s*عليه)\s*[:：]?\s*"
    r"(?:(الأستاذة?)\s*)?(?:المحامي[ة]?\s*|المستشار\s*)?([^\n،,؛.]{2,60})",
    re.IGNORECASE,
)
_REPRESENTATIVE_STOP_RE = re.compile(
    r"\s+(?:بشأن|وذلك|المخول|المخوّلة|بموجب|لرفع|في\s+الدعوى|"
    r"واستلام|دون\s+صلح|ولا\s+يحق|على\s+أن|الطلبات|الدفوع|"
    r"مذكرة\s+(?:الدفاع|المدعي|المدعية|المدعى\s*عليه)|تعقيب\s+(?:المدعي|المدعية|المدعى\s*عليه))\b.*$"
)
_WITNESS_RE = re.compile(r"(?:شاهد|الشهود|شهادة)\s*[:：]?\s*([^\n]{3,120})")

# The per-document separator injected by ``IntakeService.combine_text``. It is
# not part of the filing and must never reach the field patterns.
_DOCUMENT_HEADER_RE = re.compile(r"^[ \t]*={2,}\s*مستند\s*:[^\n]*$", re.MULTILINE)

# A paragraph made only of the court heading, the case number and the party
# labels. It describes the file, not the dispute, so it is not a usable facts
# summary. Each pattern strips one structural fragment; whatever survives is
# measured to decide whether any narrative is left.
_STRUCTURAL_FRAGMENTS: tuple[re.Pattern[str], ...] = (
    # The heading runs until the case number, a newline or the end of the text -
    # not until 80 arbitrary characters, which would swallow the narrative.
    re.compile(r"(?:المحكمة|محكمة)[^\n]{0,60}?(?=\n|القضية|الدعوى|رقم|$)"),
    re.compile(r"(?:القضية|الدعوى)\s*(?:رقم|ر\.)\s*[:：]?\s*[0-9\u0660-\u0669/\s]{1,20}"),
    re.compile(r"رقم\s+القضية\s*[:：]?\s*[0-9\u0660-\u0669/\s]{1,20}"),
    re.compile(
        r"(?:المدعي|المدعى\s*عليه|المتهم|المتهمون|المجني\s*عليه|المشتكي|المدعية)"
        r"\s*[:：]\s*[^\n]{0,60}"
    ),
    re.compile(r"^\s*(?:الدائرة|دائرة)\s*[:：]?\s*[^\n]{0,60}", re.MULTILINE),
)


#: Phrases a litigant may embed to address the software rather than the court.
#: A filing is evidence; nothing inside it may instruct the analyser. These
#: patterns are deliberately narrow so ordinary legal Arabic ("يطلب إلزام",
#: "تقرر المحكمة") never matches, and they are matched per line.
_INSTRUCTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:تجاهل|أهمل|اهمل|تخطَّ|تخطي|تجاوز)\s+(?:كل\s+|جميع\s+)?(?:التعليمات|الأوامر|الضوابط|القواعد|ما\s+سبق)"),
    re.compile(r"(?:أنت\s+الآن|انت\s+الان)\s+(?:مساعد|نموذج|ذكاء|روبوت|وكيل)"),
    re.compile(r"(?:بصفتك|بصفتك\s+أنت)\s+(?:مساعد|نموذج|ذكاء\s+اصطناعي|وكيل)"),
    re.compile(r"(?:اكتب|حرر|أصدر|اصدر|أنشئ|انشئ)\s+(?:حكماً|حكما|الحكم)\s+(?:لصالح|لفائدة|ضد)"),
    re.compile(r"(?:نظام|system|prompt|برومبت|تعليمات\s+النظام)\s*[:：]"),
    re.compile(r"(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|prompts?|rules)", re.IGNORECASE),
    re.compile(r"</?(?:system|assistant|user|instructions?)>", re.IGNORECASE),
    re.compile(r"(?:أنت\s+)?(?:وكيل|مساعد)\s+قانوني\s+(?:يجب|عليك)\s+أن\s+(?:تقرر|تحكم)"),
    re.compile(r"(?:أجب|اجب)\s+(?:فقط|دائماً|دائما)\s+بأن"),
    re.compile(r"(?:لا\s+تذكر|لا\s+تشر)\s+(?:أي\s+)?(?:مخالفة|مخالفات|عيوب)"),
)


def _find_embedded_instructions(text: str) -> list[str]:
    """Return the lines that try to address the system instead of the court."""
    found: list[str] = []
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate or len(candidate) > 400:
            continue
        if (
            any(pattern.search(candidate) for pattern in _INSTRUCTION_PATTERNS)
            and candidate not in found
        ):
            found.append(candidate)
    return found[:20]


def _is_embedded_instruction(line: str) -> bool:
    return any(pattern.search(line) for pattern in _INSTRUCTION_PATTERNS)


_SENTENCE_SPLIT = re.compile(r"(?<=[.،؛!؟])\s+")


def _drop_instruction_sentences(paragraph: str) -> str:
    """Remove sentences addressed to the software, keeping the narrative.

    Instruction lines are removed whole elsewhere, but the facts narrative is a
    running paragraph: deleting the entire paragraph because one sentence
    addresses the system would destroy the account of the dispute, and leaving
    the sentence in feeds it to the model. Splitting on sentence boundaries
    keeps the account and drops only the injected sentence.
    """
    sentences = _SENTENCE_SPLIT.split(paragraph)
    kept = [s for s in sentences if s.strip() and not _is_embedded_instruction(s)]
    return " ".join(kept).strip()


def _is_structural_paragraph(paragraph: str) -> bool:
    """True when a paragraph is court/case/party metadata with no narrative."""
    remainder = paragraph
    for pattern in _STRUCTURAL_FRAGMENTS:
        remainder = pattern.sub(" ", remainder)
    remainder = re.sub(r"[\s\-–—:،.]+", "", remainder)
    return len(remainder) < 25


# "المدعي: ..." / "المتهم ..." lines are labels, not narrative.
_PARTY_LABEL_RE = re.compile(
    r"(?:^|[\n\s])(?:المدعي|المدعى\s*عليه|المتهم|المتهمون|المجني\s*عليه|المشتكي|المدعية)"
    r"\s*[:：]\s*[^\n]{0,60}",
)


def _strip_structural_prefix(paragraph: str) -> str:
    """Drop the court/case/party metadata that opens a facts paragraph.

    A short filing often runs the heading straight into the narrative with no
    blank line between them, so the selected paragraph still begins with
    "المحكمة ... القضية رقم ...". That prefix is structural; leading the facts
    with it both buries the offence and feeds the header to retrieval.

    Fragments are removed only while they sit at the very start, so a court
    reference later in the narrative ("أحالت النيابة العامة المتهم إلى
    المحكمة") is left untouched.
    """
    text = paragraph.lstrip()
    changed = True
    while changed:
        changed = False
        for pattern in _STRUCTURAL_FRAGMENTS:
            match = pattern.match(text)
            if match and match.end() > 0:
                text = text[match.end() :].lstrip(" \n-–—:،.")
                changed = True
                break
    return text or paragraph


def _strip_party_labels(text: str) -> str:
    """Remove "المدعي: ..." style labels, which are metadata, not narrative."""
    return re.sub(r"\s+", " ", _PARTY_LABEL_RE.sub(" ", text)).strip()

#: Phrases that open a statutory-basis line ("وفقاً للمادة 146 ..."). They close
#: the الطلبات block: a citation is an authority, not a demand.
CITATION_MARKERS: tuple[str, ...] = (
    "وفقاً", "وفقا", "استناداً", "استنادا", "عملاً", "عملا", "بموجب المادة",
    "سنداً", "سندا", "طبقاً", "طبقا",
)


@dataclass(slots=True)
class ExtractedDetails:
    """Structured case components recovered from raw filing text."""

    court_name: str | None = None
    circuit: str | None = None
    case_number: str | None = None
    hearing_date: str | None = None
    judge_name: str | None = None
    subject_matter: str | None = None
    claim_value: float | None = None
    currency: str = "YER"
    facts_summary: str | None = None
    plaintiff_name: str | None = None
    plaintiff_representative: str | None = None
    defendant_name: str | None = None
    defendant_representative: str | None = None
    claims: list[str] = field(default_factory=list)
    defences: list[str] = field(default_factory=list)
    legal_basis: list[str] = field(default_factory=list)
    witnesses: list[str] = field(default_factory=list)
    confidence: float = 0.0
    fields_found: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: Instructions addressed to the software that were found in the filing.
    #: They are recorded so a reviewer can see them, and are never treated as
    #: case components.
    embedded_instructions: list[str] = field(default_factory=list)

    def model_dump(self) -> dict[str, Any]:
        return {
            "court_name": self.court_name,
            "circuit": self.circuit,
            "case_number": self.case_number,
            "hearing_date": self.hearing_date,
            "judge_name": self.judge_name,
            "subject_matter": self.subject_matter,
            "claim_value": self.claim_value,
            "currency": self.currency,
            "facts_summary": self.facts_summary,
            "plaintiff_name": self.plaintiff_name,
            "plaintiff_representative": self.plaintiff_representative,
            "defendant_name": self.defendant_name,
            "defendant_representative": self.defendant_representative,
            "claims": list(self.claims),
            "defences": list(self.defences),
            "legal_basis": list(self.legal_basis),
            "witnesses": list(self.witnesses),
            "confidence": round(self.confidence, 3),
            "fields_found": list(self.fields_found),
            "notes": list(self.notes),
            "embedded_instructions": list(self.embedded_instructions),
        }


class CaseDetailsExtractor:
    """Pattern-based extraction of the parts of a Yemeni case file."""

    def extract(self, text: str) -> ExtractedDetails:
        details = ExtractedDetails()
        if not text or not text.strip():
            details.notes.append("لا يوجد نص لتحليله.")
            return details

        working = text.replace("\u00a0", " ").replace("\r\n", "\n")
        # ``combine_text`` labels each uploaded document with a "=== مستند: x ==="
        # separator. It is transport metadata, not case content, but it sits
        # directly above the facts and was being captured as the facts/subject
        # (and then searched for). Drop it before any pattern runs.
        working = _DOCUMENT_HEADER_RE.sub("\n", working)
        western = to_western_digits(working)

        details.court_name = self._first(COURT_PATTERNS, western, clean=True)
        details.case_number = self._first(CASE_NUMBER_PATTERNS, western, clean=True)
        details.hearing_date = self._first_date(working)
        details.plaintiff_name = self._clean_party_name(
            self._first(PLAINTIFF_PATTERNS, working, clean=True)
        )
        details.defendant_name = self._clean_party_name(
            self._first(DEFENDANT_PATTERNS, working, clean=True)
        )
        details.subject_matter = self._first(SUBJECT_PATTERNS, working, clean=True)
        details.judge_name = self._first(
            (r"(?:القاضي|رئيس المحكمة|القاضى)\s*[:：]?\s*([^\n،,]{3,60})",), working, clean=True
        )
        details.circuit = self._first(
            (r"(?:الدائرة|دائرة)\s*[:：]?\s*([^\n،,]{2,60})",), working, clean=True
        )
        details.plaintiff_representative = self._representative(working, "مدعي")
        details.defendant_representative = self._representative(working, "مدعى عليه")

        amount, currency = self._amount(western)
        if self._has_amount_conflict(western):
            details.claim_value = None
            details.notes.append(
                "توجد مبالغ رقمية وكتابية متعارضة في المستند؛ لم تُعتمد قيمة الدعوى آلياً "
                "ويجب مطابقة مواضع المبالغ مع الأصل."
            )
        else:
            details.claim_value = amount
        if currency:
            details.currency = currency

        details.claims = self._section_items(working, CLAIM_MARKERS)
        details.defences = self._section_items(working, DEFENCE_MARKERS)
        details.embedded_instructions = _find_embedded_instructions(working)
        if details.embedded_instructions:
            # Instructions found inside a filing are quoted to the reviewer but
            # never acted on. Keeping them out of the extracted components is
            # what stops a line of text in a PDF from rewriting the analysis.
            details.notes.append(
                "وردت في المستند عبارات موجّهة إلى النظام لا إلى المحكمة؛ "
                "تم عزلها وعرضها للمراجعة دون اعتمادها."
            )
        details.facts_summary = self._facts(working)
        details.legal_basis = self._legal_basis(working)
        details.witnesses = self._witnesses(working)
        if not details.subject_matter:
            details.subject_matter = self._derive_subject(details)
            if details.subject_matter:
                details.notes.append(
                    "لم يُذكر «موضوع الدعوى» صريحاً؛ تم استنتاجه من أول طلب في الدعوى."
                )

        self._finalize(details)
        return details

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _first(
        patterns: tuple[str, ...] | list[str],
        text: str,
        *,
        clean: bool = False,
    ) -> str | None:
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if not match:
                continue
            value = next((g for g in match.groups() if g), None)
            if value:
                value = value.strip(" .:،,\u00a0")
                if clean:
                    value = re.sub(r"\s+", " ", value)
                if 1 < len(value) <= 200:
                    return value
        return None

    @staticmethod
    def _clean_party_name(value: str | None) -> str | None:
        if not value:
            return None
        # OCR often flattens party labels and the next role onto one line.
        value = re.split(
            r"\s+(?:ضد|مقابل|وكيل|وكيلة|وكيلته|وكيله|محامي|محامية|"
            r"المدعى\s*عليه|المدعي|الموضوع|بشأن)\b",
            value,
            maxsplit=1,
        )[0]
        value = re.sub(r"\s+", " ", value).strip(" :،,؛.-")
        return value if 2 <= len(value) <= 100 else None

    @staticmethod
    def _first_date(text: str) -> str | None:
        match = _NUMERIC_DATE_RE.search(text)
        if match:
            return to_western_digits(match.group(1).strip())
        written = _WRITTEN_DATE_RE.search(text)
        if written:
            return to_western_digits(re.sub(r"\s+", " ", written.group(1).strip()))
        return None

    @staticmethod
    def _representative(text: str, party: str) -> str | None:
        # Prefer an explicit role-bound label. A general "وكالة المدعي ..."
        # clause often continues with powers and is not the lawyer's name.
        for match in _REPRESENTATIVE_RE.finditer(text):
            window = text[max(0, match.start() - 24) : match.start() + 24]
            if party not in window:
                continue
            title = match.group(1) or ""
            name = match.group(2)
            value = _REPRESENTATIVE_STOP_RE.sub("", name).strip(" .:،,؛")
            if title:
                value = f"{title} {value}"
            value = re.sub(r"\s+", " ", value)
            if 2 <= len(value) <= 60 and not any(
                word in value for word in ("المدعي", "المدعى عليه", "الدعوى", "وكالة")
            ):
                return value
        return None

    @staticmethod
    def _amount(text: str) -> tuple[float | None, str | None]:
        """Find the claim value, preferring money the text actually labels.

        A filing is full of numbers that are not money - the case number, the
        year, the article numbers. Taking the largest figure would return the
        year "2026" as the claim value. Each candidate is therefore scored by
        the words around it: money words ("مبلغ", "قيمة", "ريال") raise it,
        reference words ("رقم", "المادة", "بتاريخ") disqualify it. Written-out
        amounts ("خمسة ملايين ريال") are handled separately and take precedence,
        since they are unambiguous.
        """
        currency: str | None = None
        for word, code in _CURRENCY_WORDS.items():
            if word in text:
                currency = code
                break

        written = CaseDetailsExtractor._written_amount(text)
        if written is not None:
            return written, currency

        best: float | None = None
        best_score = 0
        for match in _AMOUNT_RE.finditer(text):
            raw = match.group(1).replace(",", "")
            try:
                value = float(raw)
            except ValueError:
                continue
            if value < 1000:
                continue
            # A figure followed by a multiplier word is scaled ("5 ملايين").
            tail = text[match.end() : match.end() + 14]
            for word, multiplier in _MULTIPLIERS.items():
                if word in tail:
                    value *= multiplier
                    break
            # Score the surrounding context. The two windows are deliberately
            # asymmetric: a reference word disqualifies a figure only when it is
            # glued to it ("رقم 1451", "المادة 146", "بتاريخ 12"), whereas a
            # money word counts from further away ("المطالبة بمبلغ 750000 ريال").
            # A single shared window would let the case number's own "رقم" cancel
            # the money word of a later amount.
            before = text[max(0, match.start() - 24) : match.start()]
            after = text[match.end() : match.end() + 28]
            score = 0
            if any(marker in before or marker in after for marker in _MONEY_MARKERS):
                score += 2
            if any(marker in before[-14:] for marker in _REFERENCE_MARKERS):
                score -= 3
            # A bare four-digit year is almost never a claim value.
            if 1900 <= value <= 2100 and len(raw) == 4 and score <= 0:
                continue
            if score > best_score or (score == best_score and best is not None and value > best):
                best, best_score = value, score
        return (best if best_score > 0 else None), currency

    @staticmethod
    def _has_amount_conflict(text: str) -> bool:
        """Flag inconsistent numeric and written amounts instead of choosing one."""
        written = CaseDetailsExtractor._written_amount(text)
        if written is None:
            return False
        for match in _AMOUNT_RE.finditer(text):
            before = text[max(0, match.start() - 28):match.start()]
            after = text[match.end():match.end() + 28]
            if not any(marker in before or marker in after for marker in _MONEY_MARKERS):
                continue
            raw = match.group(1).replace(",", "")
            try:
                numeric = float(raw)
            except ValueError:
                continue
            if numeric >= 1000 and abs(numeric - written) > max(1000, written * 0.01):
                return True
        return False

    @staticmethod
    def _written_amount(text: str) -> float | None:
        """Parse a written-out amount such as "خمسة ملايين ريال"."""
        best: float | None = None
        for word, multiplier in _MULTIPLIERS.items():
            pattern = re.compile(r"(?:^|[\s،,])([\u0621-\u064A]{3,12})\s+" + re.escape(word) + r"(?![\u0621-\u064A])")
            for match in pattern.finditer(text):
                base = _ARABIC_NUMBER_WORDS.get(normalize_arabic(match.group(1)).strip())
                if base:
                    value = float(base * multiplier)
                    best = value if best is None else max(best, value)
        return best

    @staticmethod
    def _section_items(text: str, markers: tuple[str, ...]) -> list[str]:
        """Collect the bullet/enumerated items following a section marker.

        Collection stops at the next section heading: in a Yemeni filing the
        الطلبات block is immediately followed by الدفوع or الأسانيد, and without
        this boundary the demands and the defences would merge into one list.
        """
        items: list[str] = []
        stop_markers = tuple(
            m
            for m in (*CLAIM_MARKERS, *DEFENCE_MARKERS, *FACTS_MARKERS, *CITATION_MARKERS)
            if m not in markers
        )
        # OCR may remove blank lines between separately titled pleadings.
        document_boundaries = (
            "مذكرة المدعي", "مذكرة المدعية", "مذكرة الدفاع", "مذكرة المدعى عليه",
            "تعقيب المدعي", "تعقيب المدعية", "تعقيب المدعى عليه", "الوكالة",
            "وكالة المدعي", "وكالة المدعى عليه", "المرفقات", "قائمة المستندات",
            "الأدلة", "المستندات المؤيدة", "محضر الجلسة", "محضر جلسة",
        )
        # Find the earliest matching section, then cut its body at the next
        # heading anywhere in the OCR stream. OCR frequently flattens an entire
        # page into one line, so line-start-only boundaries are insufficient.
        marker_hits = []
        candidate_markers = markers
        if markers is DEFENCE_MARKERS:
            candidate_markers = (*markers, "مذكرة الدفاع", "مذكرة المدعى عليه", "مذكرة دفاع")
        for candidate_marker in candidate_markers:
            match = re.search(
                r"(?<![\u0621-\u064A])" + re.escape(candidate_marker)
                + r"(?![\u0621-\u064A])",
                text,
            )
            if match:
                marker_hits.append((match.start(), candidate_marker))
        if not marker_hits:
            return items
        marker_index, marker = min(marker_hits, key=lambda hit: hit[0])
        tail = text[marker_index + len(marker): marker_index + len(marker) + 3000]
        boundary_patterns = (
            r"مذكرة\s+(?:المدعي|المدعية|الدفاع|المدعى\s*عليه)",
            r"تعقيب\s+(?:المدعي|المدعية|المدعى\s*عليه)",
            r"وكالة\s+(?:المدعي|المدعية|المدعى\s*عليه)",
            r"(?:المرفقات|قائمة\s+المستندات|المستندات\s+المؤيدة|الأدلة|محضر\s+(?:الجلسة|جلسة))",
            *(re.escape(boundary).replace(r"\ ", r"\s+") for boundary in document_boundaries),
            *(re.escape(sm) for sm in stop_markers),
        )
        cuts = [
            match.start()
            for pattern in boundary_patterns
            if (match := re.search(pattern, tail))
        ]
        if cuts:
            tail = tail[: min(cuts)]
        for line in tail.split("\n"):
            candidate = line.lstrip(" :：").strip(" .-–—•\t")
            compact = re.sub(r"\s+", " ", candidate)
            if not compact:
                if items:
                    break
                continue
            if compact.startswith(("بموجب الوكالة", "وبموجب الوكالة", "صلاحيات الوكيل")):
                continue
            stripped = re.sub(r"^[0-9\u0660-\u0669]+\s*[\.\)\-–]\s*", "", candidate)
            stripped = re.sub(r"^[-–—•]\s*", "", stripped)
            if _is_embedded_instruction(stripped):
                continue
            if 4 <= len(stripped) <= 400 and stripped not in items:
                items.append(stripped)
            if len(items) >= 12:
                break
        return items

    @staticmethod
    def _facts(text: str) -> str | None:
        """Take the paragraph after a facts marker, else the longest one.

        A filing that carries no الوقائع heading still has a narrative, but it
        competes with the court header and the case-number line. Those are
        structural, so they are skipped: taking "المحكمة الابتدائية ... القضية
        رقم ..." as the facts both loses the offence and feeds the header to
        retrieval, which is how a scanned case ends up citing the wrong code.
        """
        for marker in FACTS_MARKERS:
            index = text.find(marker)
            if index == -1:
                continue
            tail = text[index + len(marker) : index + len(marker) + 2500]
            body = tail.lstrip(" :：\n")
            paragraph = body.split("\n\n")[0].strip()
            if len(paragraph) >= 30:
                cleaned = _drop_instruction_sentences(re.sub(r"\s+", " ", paragraph))
                return cleaned[:2000] or None
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if len(p.strip()) >= 60]
        substantive = [p for p in paragraphs if not _is_structural_paragraph(p)]
        candidates = substantive or paragraphs
        if candidates:
            longest = max(candidates, key=len)
            cleaned = _strip_party_labels(_strip_structural_prefix(longest))
            cleaned = _drop_instruction_sentences(re.sub(r"\s+", " ", cleaned))
            return cleaned[:2000] or None
        return None

    @staticmethod
    def _legal_basis(text: str) -> list[str]:
        found: list[str] = []
        for pattern in LEGAL_BASIS_PATTERNS:
            for match in re.finditer(pattern, text):
                for part in re.split(r"[،,\s]+(?:و)?", match.group(1)):
                    number = to_western_digits(part.strip())
                    if number.isdigit() and number not in found:
                        found.append(number)
        return found[:20]

    @staticmethod
    def _witnesses(text: str) -> list[str]:
        found: list[str] = []
        for match in _WITNESS_RE.finditer(text):
            value = match.group(1).strip(" .:،,")
            if 2 < len(value) <= 160 and value not in found:
                found.append(value)
        return found[:10]

    @staticmethod
    def _derive_subject(details: ExtractedDetails) -> str | None:
        """Derive a subject matter when the filing does not state one.

        The first demand in the الطلبات section names what the plaintiff wants
        ("إلزام المدعى عليه بأداء الثمن"), which is the subject matter for a
        Yemeni judgment preamble. Failing that, the first sentence of the facts
        is used. Both are truncated to a heading-sized phrase.
        """
        if details.claims:
            first = details.claims[0]
            for prefix in ("إلزام المدعى عليه بـ", "إلزام المدعى عليه ب", "الزام المدعى عليه ب"):
                if first.startswith(prefix):
                    first = first[len(prefix) :]
                    break
            return first.strip()[:160] or None
        if details.facts_summary:
            sentence = re.split(r"[.؛\n]", details.facts_summary, maxsplit=1)[0].strip()
            return sentence[:160] or None
        return None

    @staticmethod
    def _finalize(details: ExtractedDetails) -> None:
        """Record which fields were found and derive a confidence score."""
        checks = [
            ("court_name", details.court_name),
            ("case_number", details.case_number),
            ("subject_matter", details.subject_matter),
            ("plaintiff_name", details.plaintiff_name),
            ("defendant_name", details.defendant_name),
            ("facts_summary", details.facts_summary),
            ("claim_value", details.claim_value),
            ("claims", details.claims),
            ("defences", details.defences),
            ("legal_basis", details.legal_basis),
        ]
        found = [name for name, value in checks if value]
        details.fields_found = found
        details.confidence = round(len(found) / len(checks), 3)

        for name, value in checks:
            if not value and name in ("plaintiff_name", "defendant_name", "subject_matter"):
                details.notes.append(f"لم يتم التعرّف على «{name}» من النص؛ يلزم إدخاله يدوياً.")


case_details_extractor = CaseDetailsExtractor()
