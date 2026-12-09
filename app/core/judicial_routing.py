"""Judicial routing dimensions (أبعاد التصنيف القضائي).

A Yemeni case is not described by one label. The same dispute has five
independent attributes, and conflating them is what routed a commercial supply
claim into an enforcement file:

* ``case_type``      — the branch of substantive law: civil, commercial, criminal…
* ``court_level``    — the degree of litigation: first instance, appeal, supreme.
* ``procedural_stage`` — where the file stands: filing, pleadings, evidence…
* ``subject_matter``  — what the dispute is about, in the filer's words.
* ``request_nature`` — whether the filing asks for a decision or for enforcement
  of one already issued.

Only ``case_type`` selects the statutes to search, so only it is a closed
vocabulary. The others are descriptive: they route the file and drive the
draft-readiness gate, and a wrong value there is a scheduling error rather than
a wrong-law error.

Enforcement is modelled as ``request_nature == "تنفيذ"``, never as a case type.
"تنفيذ عقد" (performing a contract) is a fact about a commercial dispute; it is
not an execution file. Treating the word as a case type is precisely the bug
this module removes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.text_utils import normalize_arabic


def _fold(text: str) -> str:
    """Normalise Arabic and drop a word-final alef, matching the classifier."""
    normalized = normalize_arabic(text or "")
    words = []
    for word in normalized.split(" "):
        if len(word) >= 4 and word.endswith("ا"):
            word = word[:-1]
        words.append(word)
    return " ".join(words)


def _phrase(term: str) -> re.Pattern[str]:
    """Boundary-aware pattern for a multi-word Arabic term."""
    words = [w for w in _fold(term).split(" ") if w]
    if not words:
        return re.compile(r"(?!x)x")
    body = r"\s+".join(r"(?:ال)?" + re.escape(w) for w in words)
    return re.compile(
        r"(?<![\u0621-\u064Aa-z0-9])(?:[وفبلك]{0,2})?(?:ال)?" + body
        + r"(?![\u0621-\u064Aa-z0-9])"
    )


# --------------------------------------------------------------------------- #
# Court level (درجة التقاضي)
# --------------------------------------------------------------------------- #
COURT_LEVEL_LABELS: dict[str, str] = {
    "ابتدائي": "محكمة ابتدائية",
    "استئناف": "محكمة استئناف",
    "عليا": "المحكمة العليا",
    "": "غير محددة",
}

#: Ordered by specificity: "الاستئناف" must win over the generic "محكمة".
_COURT_LEVEL_TERMS: tuple[tuple[str, str], ...] = (
    ("استئناف", "استئناف"),
    ("الاستئنافية", "استئناف"),
    ("المحكمة العليا", "عليا"),
    ("الدائرة العليا", "عليا"),
    ("الابتدائية", "ابتدائي"),
    ("الابتدائي", "ابتدائي"),
)

# --------------------------------------------------------------------------- #
# Procedural stage (المرحلة الإجرائية)
# --------------------------------------------------------------------------- #
STAGE_LABELS: dict[str, str] = {
    "filing": "قيد القيد",
    "pleadings": "تبادل المذكرات",
    "investigation": "التحقيق",
    "evidence": "الإثبات",
    "hearing": "المرافعة",
    "deliberation": "المداولة",
    "judgment": "صدور الحكم",
    "appeal": "الطعن",
    "enforcement": "التنفيذ",
    "": "غير محددة",
}

_STAGE_TERMS: tuple[tuple[str, str], ...] = (
    ("قيد القيد", "filing"),
    ("تبادل المذكرات", "pleadings"),
    ("المرافعة", "hearing"),
    ("المداولة", "deliberation"),
    ("تحقيق", "investigation"),
    ("الإثبات", "evidence"),
    ("الطعن", "appeal"),
)

# --------------------------------------------------------------------------- #
# Request nature (طبيعة الطلب)
# --------------------------------------------------------------------------- #
REQUEST_NATURES: dict[str, str] = {
    "موضوع": "موضوع",
    "تنفيذ": "تنفيذ",
    "مستعجل": "مستعجل",
}
REQUEST_NATURE_LABELS: dict[str, str] = {
    "موضوع": "دعوى موضوعية",
    "تنفيذ": "طلب تنفيذ",
    "مستعجل": "طلب مستعجل",
}

#: Terms that make a filing an *enforcement* request. Each names an enforcement
#: act or instrument; a bare "تنفيذ" is deliberately absent, because it is the
#: ordinary Arabic word for carrying out a contract.
_EXECUTION_TERMS: tuple[str, ...] = (
    "طلب تنفيذ",
    "تنفيذ حكم",
    "تنفيذ السند",
    "سند تنفيذي",
    "السند التنفيذي",
    "قاضي التنفيذ",
    "دائرة التنفيذ",
    "إدارة التنفيذ",
    "مأمور التنفيذ",
    "إشكال في التنفيذ",
    "تنفيذ جبري",
    "حجز أموال",
    "بيع بالمزاد",
    "مزاد علني",
    "منع من السفر",
    "حكم واجب النفاذ",
    "صيغة تنفيذية",
)

#: Terms that make a filing an urgent/interim application.
_URGENT_TERMS: tuple[str, ...] = (
    "طلب مستعجل",
    "أمر على عريضة",
    "الأمر على عريضة",
    "إجراء وقتي",
    "إجراءات وقتية",
    "وقف تنفيذ القرار",
    "منع من السفر",
    "توقيع الحجز التحفظي",
    "الحجز التحفظي",
)

_URGENT_PATTERN = re.compile(
    r"(?:^|[\s،.])(?:على وجه السرعة|صفة مستعجلة|صفة الاستعجال)(?![\u0621-\u064A])"
)


@dataclass(slots=True)
class JudicialRouting:
    """The five routing dimensions of one filing."""

    case_type: str
    court_level: str = ""
    procedural_stage: str = ""
    request_nature: str = "موضوع"
    subject_matter: str | None = None
    signals: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def model_dump(self) -> dict[str, Any]:
        return {
            "case_type": self.case_type,
            "court_level": self.court_level,
            "court_level_label": COURT_LEVEL_LABELS.get(self.court_level, ""),
            "procedural_stage": self.procedural_stage,
            "procedural_stage_label": STAGE_LABELS.get(self.procedural_stage, ""),
            "request_nature": self.request_nature,
            "request_nature_label": REQUEST_NATURE_LABELS.get(self.request_nature, ""),
            "subject_matter": self.subject_matter,
            "signals": {k: list(v) for k, v in self.signals.items()},
            "notes": list(self.notes),
        }


def detect_court_level(text: str) -> tuple[str, list[str]]:
    folded = _fold(text)
    for term, level in _COURT_LEVEL_TERMS:
        if _phrase(term).search(folded):
            return level, [term]
    return "", []


def detect_stage(text: str) -> tuple[str, list[str]]:
    folded = _fold(text)
    for term, stage in _STAGE_TERMS:
        if _phrase(term).search(folded):
            return stage, [term]
    return "", []


def detect_request_nature(text: str) -> tuple[str, list[str]]:
    """Return ``("تنفيذ" | "مستعجل" | "موضوع", matched terms)``.

    Enforcement is only concluded from an enforcement *act*. A filing that both
    asks for enforcement and carries an urgent application is treated as
    enforcement, because that is the file the clerk must open.
    """
    folded = _fold(text)
    execution_hits = [t for t in _EXECUTION_TERMS if _phrase(t).search(folded)]
    if execution_hits:
        return "تنفيذ", execution_hits
    urgent_hits = [t for t in _URGENT_TERMS if _phrase(t).search(folded)]
    if _URGENT_PATTERN.search(folded):
        urgent_hits.append("صفة مستعجلة")
    if urgent_hits:
        return "مستعجل", urgent_hits
    return "موضوع", []


def build_routing(
    text: str,
    case_type: str,
    *,
    subject_matter: str | None = None,
    declared_request_nature: str | None = None,
) -> JudicialRouting:
    """Assemble all routing dimensions for one filing.

    ``case_type`` comes from the weighted classifier; this function never
    re-derives it, so the two cannot disagree.
    """
    court_level, level_signals = detect_court_level(text)
    stage, stage_signals = detect_stage(text)
    nature, nature_signals = detect_request_nature(text)
    if declared_request_nature in REQUEST_NATURES:
        nature = declared_request_nature

    routing = JudicialRouting(
        case_type=case_type,
        court_level=court_level,
        procedural_stage=stage,
        request_nature=nature,
        subject_matter=subject_matter,
        signals={
            "court_level": level_signals,
            "procedural_stage": stage_signals,
            "request_nature": nature_signals,
        },
    )
    if nature == "تنفيذ" and case_type not in ("تنفيذ",):
        routing.notes.append(
            "النص يتضمن طلب تنفيذ؛ الطلب يُعالج في دائرة التنفيذ بينما يبقى "
            "تصنيف الموضوع على ما هو عليه."
        )
    return routing
