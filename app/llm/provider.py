"""Chat LLM providers with a strict JSON contract.

Providers
---------
* ``MockLLMProvider`` - deterministic, offline. It never fabricates statute
  text: it composes its answers purely from the RETRIEVED_STATUTES block it is
  handed, which makes the end-to-end pipeline verifiable in CI and demos.
* ``OpenAIProvider`` / ``OpenAICompatibleProvider`` - OpenAI Chat Completions
  with ``response_format={"type": "json_object"}`` and temperature 0.
* ``AnthropicProvider`` - Messages API, JSON enforced by the prompt plus a
  tolerant parser.

Every provider returns a ``Completion`` carrying the raw text, the parsed JSON
(when available) and token accounting.
"""
from __future__ import annotations

import inspect
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.config import settings
from app.core.errors import LLMError
from app.core.logging import get_logger
from app.llm.retry import STATUS_RE, error_text

logger = get_logger(__name__)

_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.DOTALL)


def _accepts(callable_obj: Any, parameter: str) -> bool:
    """True when ``callable_obj`` binds a keyword argument named ``parameter``.

    The provider SDKs move parameters between majors (``anthropic`` 2 dropped
    ``temperature`` from ``messages.create``); probing once at construction lets
    one code path serve both the old and new signatures.
    """
    try:
        return parameter in inspect.signature(callable_obj).parameters
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return False


@dataclass(slots=True)
class ChatMessage:
    role: str
    content: str


@dataclass(slots=True)
class Completion:
    text: str
    data: dict[str, Any] | None = None
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    provider: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class LLMProvider(Protocol):
    name: str
    model: str

    async def complete(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        json_mode: bool = True,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> Completion: ...


def parse_json_response(text: str) -> dict[str, Any] | None:
    """Best-effort extraction of a JSON object from an LLM answer."""
    if not text:
        return None
    candidates: list[str] = []
    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        candidates.append(stripped)
    candidates.extend(_JSON_BLOCK.findall(text))
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"items": parsed}
    return None


# ---------------------------------------------------------------------------
# Offline deterministic provider
# ---------------------------------------------------------------------------
class MockLLMProvider:
    """Produces schema-valid, citation-grounded answers without any network call.

    The provider inspects the prompt for the structured blocks emitted by
    ``app.llm.prompts`` and answers with content derived exclusively from them,
    honouring the same anti-hallucination contract as the hosted models.
    """

    name = "mock"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or "mock-legal-reasoner"

    async def complete(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        json_mode: bool = True,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> Completion:
        prompt = "\n\n".join(m.content for m in messages)
        articles = _parse_retrieved_articles(prompt)
        data = self._dispatch(system, prompt, articles)
        text = json.dumps(data, ensure_ascii=False)
        return Completion(
            text=text,
            data=data,
            model=self.model,
            provider=self.name,
            prompt_tokens=len(prompt) // 4,
            completion_tokens=len(text) // 4,
        )

    @staticmethod
    def _dispatch(system: str, prompt: str, articles: list[dict[str, Any]]) -> dict[str, Any]:
        task = _detect_task(system)
        if task == "query_expansion":
            return {"queries": _mock_queries(prompt)}
        if task == "evidence_analysis":
            return _mock_evidence(prompt, articles)
        if task == "judgment_draft":
            return _mock_judgment(prompt, articles)
        if task == "legal_reasoning":
            return _mock_reasoning(prompt, articles)
        if task == "case_classification":
            return _mock_classification(prompt)
        if task == "legal_assistant":
            return _mock_assistant(prompt, articles)
        if task == "legal_draft":
            return _mock_draft(prompt, articles)
        return {"answer": "لا يمكن إصدار إجابة دون نصوص قانونية مسترجعة."}


MOCK_TASK_MARKERS: list[tuple[str, str]] = [
    ("judgment_draft", "مسودات الأحكام"),
    ("evidence_analysis", "تقييم الأدلة"),
    ("legal_reasoning", "منهجية التحليل الإلزامية"),
    ("query_expansion", "استعلامات البحث"),
    ("case_classification", "تصنيف الدعاوى أمام المحاكم اليمنية"),
    ("legal_assistant", "المساعد القانوني الذكي"),
    ("legal_draft", "المساعد الصائغ"),
]


def _detect_task(system: str) -> str:
    """Identify which chain is calling, using unambiguous prompt markers."""
    for task, marker in MOCK_TASK_MARKERS:
        if marker in system:
            return task
    return "unknown"


def _parse_retrieved_articles(prompt: str) -> list[dict[str, Any]]:
    """Recover the retrieved statute block from the rendered prompt."""
    articles: list[dict[str, Any]] = []
    pattern = re.compile(
        r"^\[(\d+)\]\s+(?P<label>.+?)\s+من\s+(?P<law>.+)$", re.MULTILINE
    )
    content_pattern = re.compile(r"^\s*النص:\s*(?P<text>.+)$", re.MULTILINE)
    positions = [(m.start(), m) for m in pattern.finditer(prompt)]
    contents = [(m.start(), m.group("text").strip()) for m in content_pattern.finditer(prompt)]
    for pos, match in positions:
        body = ""
        for cpos, ctext in contents:
            if cpos > pos:
                body = ctext
                break
        articles.append(
            {
                "article_label": match.group("label").strip(),
                "law_title": match.group("law").strip(),
                "content": body,
            }
        )
    return articles


def _mock_queries(prompt: str) -> list[str]:
    keywords = [
        w
        for w in re.findall(r"[\u0621-\u064A]{4,}", prompt)
        if w
        not in {"المادة", "القانون", "المحكمة", "الوقائع", "المدعي", "المدعى"}
    ]
    unique: list[str] = []
    for word in keywords:
        if word not in unique:
            unique.append(word)
        if len(unique) >= 5:
            break
    return unique or ["الالتزام", "التعويض"]


def _mock_evidence(prompt: str, articles: list[dict[str, Any]]) -> dict[str, Any]:
    titles = re.findall(r"^\s*\d+\.\s+\[(\w+)\]\s+\((\w+)\)\s+(.+)$", prompt, re.MULTILINE)
    strength_by_type = {
        "admission": ("decisive", 0.95),
        "contract": ("strong", 0.85),
        "receipt": ("strong", 0.8),
        "document": ("moderate", 0.6),
        "correspondence": ("moderate", 0.55),
        "witness": ("moderate", 0.5),
        "expert": ("strong", 0.75),
        "digital": ("weak", 0.35),
        "audio": ("weak", 0.3),
        "video": ("weak", 0.3),
        "photo": ("weak", 0.25),
    }
    assessments = []
    for role, kind, title in titles:
        strength, weight = strength_by_type.get(kind, ("moderate", 0.5))
        assessments.append(
            {
                "evidence_title": title.strip(),
                "submitted_by": role,
                "proof_category": _proof_category(kind),
                "strength": strength,
                "admissibility": "admissible",
                "weight": weight,
                "assessment": (
                    f"دليل من نوع ({kind}) مُقدَّم من {role}؛ قُدِّر وزنه الترجيحي بـ {weight} "
                    "وفق قواعد الإثبات العامة في القانون اليمني، مع مراعاة عدم وجود طعن "
                    "بالتزوير أو مطعن شكلي في الملف."
                ),
                "cited_articles": [a["article_label"] for a in articles[:1]],
            }
        )
    if not assessments:
        assessments.append(
            {
                "evidence_title": "لا توجد أدلة مرفقة",
                "submitted_by": "plaintiff",
                "proof_category": None,
                "strength": "weak",
                "admissibility": "requires_verification",
                "weight": 0.0,
                "assessment": "لم تُرفق أدلة بالملف، ولا يمكن للمحكمة أن تبني قضاءها على مجرد ادعاء.",
                "cited_articles": [],
            }
        )
    return {"assessments": assessments}


def _proof_category(kind: str) -> str | None:
    return {
        "admission": "إقرار",
        "contract": "كتابة",
        "receipt": "كتابة",
        "document": "كتابة",
        "correspondence": "كتابة",
        "witness": "شهادة",
        "expert": "خبرة",
        "inspection": "معاينة",
        "oath": "يمين",
        "presumption": "قرينة",
        "digital": "قرينة",
    }.get(kind)


def _mock_reasoning(prompt: str, articles: list[dict[str, Any]]) -> dict[str, Any]:
    cited = [
        {
            "article_label": a["article_label"],
            "law_title": a["law_title"],
            "quote": a["content"][:400],
            "relevance": "سند قانوني مباشر للفصل في موضوع الدعوى.",
        }
        for a in articles[:4]
    ]
    steps = [
        {
            "step": index + 1,
            "question": f"تطبيق {a['article_label']} من {a['law_title']} على وقائع الدعوى",
            "analysis": f"وحيث إن نص {a['article_label']} يقضي بأن: «{a['content'][:200]}…»",
            "conclusion": "يترتب على ما تقدم إعمال هذا النص في مواجهة الطرف المُلزَم به.",
            "cited_articles": [a["article_label"]],
        }
        for index, a in enumerate(articles[:4])
    ]
    return {
        "summary": "وحيث إن المحكمة استعرضت نص الدعوى وردود المدعى عليه والأدلة المقدمة، "
        "ووجدت أن النصوص القانونية المسترجعة تكفي للفصل في المسائل المطروحة.",
        "burden_of_proof": "البينة على من ادعى واليمين على من أنكر؛ وعليه يجب على المدعي "
        "إثبات دعواه، فإن عجز كان القول قول المدعى عليه مع يمينه.",
        "evidence_analysis": [],
        "legal_analysis": steps,
        "cited_articles": cited,
        "defendant_defences_assessment": [
            "لم تُقدَّم دفوع شكلية مانعة من نظر الدعوى بحسب ما ورد في الملف."
        ],
        "precedents": [],
    }


def _mock_classification(prompt: str) -> dict[str, Any]:
    """Echo the deterministic classifier's leading candidate.

    The offline provider must never *decide* a case type on its own - the
    lexicon is the authority. It simply returns the highest-scoring candidate
    the caller already computed, which makes the LLM path exercisable offline
    while keeping the deterministic model in charge.
    """
    initial = _first_match(prompt, r"التصنيف المبدئي[:：]?\s*([^\n]+)")
    candidates = re.findall(r"-\s*([\u0621-\u064A]+)\s*\(درجة", prompt)
    chosen = (initial or (candidates[0] if candidates else "مدني")).strip()
    return {
        "case_type": chosen,
        "reason": "أُبقي التصنيف المبدئي المحسوب من مؤشرات النص (مزوّد محلي دون شبكة).",
    }


def _mock_assistant(prompt: str, articles: list[dict[str, Any]]) -> dict[str, Any]:
    """Answer a legal question from the retrieved statutes only.

    The offline provider must never invent a rule. It repeats the question it
    was asked and grounds every sentence in a statute that the retriever
    actually returned, mirroring the anti-hallucination contract of the hosted
    models so the assistant path is verifiable without a network.
    """
    question = _case_field(prompt, "السؤال") or _first_match(
        prompt, r"«سؤال المستخدم»[:：]?\s*([^\n]+)"
    )
    question = (question or "استفسار قانوني").strip()
    if not articles:
        return {
            "question": question,
            "answer": (
                "لم يتم العثور على نصوص قانونية يمنية مطابقة لسؤالك في المدونة الحالية، "
                "ولا يمكن إصدار إجابة موثقة دون سند قانوني. يرجى إعادة صياغة السؤال أو "
                "إثراء المدونة بالنصوص ذات الصلة."
            ),
            "reasoning": ["لا توجد نصوص مسترجعة تُسنِد إجابةً موثقة."],
            "cited_articles": [],
            "gap": "لا تتوفر نصوص قانونية مطابقة في قاعدة البيانات.",
        }
    primary = articles[0]
    others = articles[1:4]
    citations = [
        {
            "article_label": a["article_label"],
            "law_title": a["law_title"],
            "quote": (a.get("content") or "")[:240],
            "relevance": "سند مباشر للاستفسار المطروح.",
        }
        for a in articles[:4]
    ]
    reasoning = [
        f"السؤال القانوني: {question}",
        f"النص الأنسب: {primary['article_label']} من {primary['law_title']}، "
        "ويُطبَّق على الوقائع المعروضة بحسب عموم لفظه.",
    ]
    if others:
        reasoning.append(
            "وتُعضّد ذلك النصوص: "
            + "، ".join(f"{a['article_label']} من {a['law_title']}" for a in others)
            + "."
        )
    return {
        "question": question,
        "answer": (
            f"الخلاصة: يُرجع في المسألة المطروحة إلى {primary['article_label']} من "
            f"{primary['law_title']}؛ إذ ينص على: «{(primary.get('content') or '')[:200]}». "
            "ويُستنتج من ذلك الحكم المطلوب على النحو المبيَّن في أسباب الاستدلال أدناه."
        ),
        "reasoning": reasoning,
        "cited_articles": citations,
        "gap": None,
    }


def _mock_draft(prompt: str, articles: list[dict[str, Any]]) -> dict[str, Any]:
    """Draft a legal document offline, grounded in the retrieved statutes.

    The offline path composes the document skeleton and cites only statutes the
    retriever returned, so the drafting endpoint is verifiable without a
    network. It never invents an article.
    """
    draft_type = _first_match(prompt, r"نوع المستند المطلوب[:：]?\s*([\w_]+)") or "memo"
    brief = _first_match(prompt, r"«موجز الصياغة»[:：]?\s*\n?-?\s*([^\n]+)") or ""
    brief = brief.strip() or "الموضوع المطلوب صياغته."
    citations = [
        {
            "article_label": a["article_label"],
            "law_title": a["law_title"],
            "quote": (a.get("content") or "")[:240],
            "relevance": "سند قانوني من النصوص المسترجعة.",
        }
        for a in articles[:5]
    ]
    titles = {
        "contract": "مسودة عقد",
        "defence": "مذكرة دفاع",
        "charge": "قرار اتهام",
        "memo": "مذكرة قانونية",
        "judgment_note": "حيثيات حكم",
    }
    title = titles.get(draft_type, "مستند قانوني")
    legal_basis = (
        "؛ ".join(
            f"{c['article_label']} من {c['law_title']}" for c in citations
        )
        or "لا توجد نصوص مسترجعة"
    )
    sections = {
        "contract": [
            ("التمهيد", brief),
            ("أطراف العقد", "الطرف الأول والطرف الثاني وفق بيانات الطلب."),
            ("موضوع العقد والالتزامات", "يلتزم كل طرف بما ورد في الموجز أعلاه."),
            ("الضمانات والغرامات", f"تُقنَّن الالتزامات وفقاً لـ: {legal_basis}."),
            ("القانون الواجب التطبيق وتسوية النزاع", f"يخضع العقد للقانون اليمني، وأساسه: {legal_basis}."),
        ],
        "defence": [
            ("الوقائع", brief),
            ("الدفوع الشكلية", "لا يظهر دفع شكلي يوقف النظر في الدعوى."),
            ("الدفوع الموضوعية", f"تُبنى الدفوع على: {legal_basis}."),
            ("الطلبات", "الحكم برفض الدعوى وإلزام المدعي بالمصاريف."),
        ],
        "charge": [
            ("الوقائع", brief),
            ("التوصيف القانوني", f"تُوصَّف الوقائع استناداً إلى: {legal_basis}."),
            ("الأدلة", "الأدلة المرفقة بالملف وأقوال الشهود."),
            ("منطوق القرار", "إحالة المتهم إلى المحكمة المختصة."),
        ],
        "memo": [
            ("المسألة القانونية", brief),
            ("الأسانيد", f"السند القانوني: {legal_basis}."),
            ("التحليل", "يُطبَّق النص على الوقائع وفق عموم لفظه."),
            ("الخلاصة", "الأخذ بالرأي القانوني المبني على النصوص أعلاه."),
        ],
        "judgment_note": [
            ("الوقائع الموجزة", brief),
            ("الأسباب القانونية", f"وحيث إنه استناداً إلى: {legal_basis}."),
            ("النتيجة", "ترتيب الأثر القانوني على الوقائع."),
        ],
    }
    lines = [f"# {title}", "", f"**الموجز:** {brief}", ""]
    for index, (heading, body) in enumerate(sections.get(draft_type, sections["memo"]), start=1):
        lines.append(f"## {index}. {heading}")
        lines.append(body)
        lines.append("")
    if citations:
        lines.append("## المراجع القانونية")
        for c in citations:
            lines.append(f"- {c['article_label']} — {c['law_title']}")
    else:
        lines.append("## المراجع القانونية")
        lines.append("- لا توجد نصوص قانونية مسترجعة.")
    notes = [] if articles else ["لم يتم العثور على نصوص مطابقة؛ يلزم إثراء المدونة."]
    return {
        "title": title,
        "markdown": "\n".join(lines).strip(),
        "cited_articles": citations,
        "notes": notes,
    }


def _mock_judgment(prompt: str, articles: list[dict[str, Any]]) -> dict[str, Any]:
    case_number = _case_field(prompt, "رقم القضية")
    plaintiff = _case_field(prompt, "المدعي") or "المدعي"
    defendant = _case_field(prompt, "المدعى عليه") or "المدعى عليه"
    subject = _case_field(prompt, "موضوع الدعوى") or "موضوع الدعوى"
    court = _case_field(prompt, "المحكمة") or settings.default_court_name
    facts_summary = _case_field(prompt, "ملخص الوقائع")
    basis = [a["article_label"] for a in articles[:3]] or ["المواد القانونية المسترجعة"]
    narrative = (
        f"تخلص وقائع الدعوى في أن المدعي {plaintiff} أقام الدعوى رقم {case_number or '—'} "
        f"ضد المدعى عليه {defendant} بخصوص {subject}، وقد أنكر المدعى عليه ما نُسب إليه."
    )
    if facts_summary:
        narrative = f"{narrative} وخلاصة ما أورده المدعي أن {facts_summary}"
    return {
        "preamble": {
            "court_name": court,
            "case_number": case_number,
            "jurisdiction": settings.jurisdiction,
            "plaintiff": {"name": plaintiff},
            "defendant": {"name": defendant},
            "subject_matter": subject,
            "attendance": "حضر الطرفان أو من يمثلهما قانوناً.",
        },
        "facts": {
            "narrative": narrative,
            "plaintiff_claims": [],
            "defendant_responses": [],
            "disputed_points": ["مدى ثبوت الحق المطالب به"],
            "undisputed_points": [],
        },
        "reasoning": _mock_reasoning(prompt, articles),
        "verdict": {
            "summary": "حكمت المحكمة بقبول الدعوى شكلاً، وفي الموضوع بإلزام المدعى عليه بما "
            "تقضي به النصوص القانونية المستشهد بها.",
            "items": [
                {
                    "decision": "قبول",
                    "subject": "الدعوى شكلاً",
                    "detail": "قبول الدعوى شكلاً لاستيفائها أوضاعها الشكلية المقررة قانوناً.",
                    "legal_basis": basis,
                },
                {
                    "decision": "إلزام",
                    "subject": subject,
                    "detail": "إلزام المدعى عليه بتنفيذ ما تقتضيه النصوص القانونية المستشهد بها "
                    "في الأسباب.",
                    "legal_basis": basis,
                },
                *_mock_financial_awards(prompt, basis),
            ],
            "costs": "ألزمت المحكمة المدعى عليه بالمصاريف ومقابل أتعاب المحاماة.",
            "final": True,
            "appeal_deadline": "خلال ثلاثين يوماً من تاريخ صدور الحكم أو إعلانه.",
        },
    }


def _mock_financial_awards(prompt: str, basis: list[str]) -> list[dict[str, Any]]:
    """Emit a quantified «إلزام» verdict item per commercial financial line.

    The offline mock has no reasoning to do, but a commercial case still needs a
    figure in the verdict or the awarded column stays empty and the financial
    summary cannot be exercised. The acknowledged amount is awarded when the
    defendant admitted it; otherwise the claimed amount is used.
    """
    if "البيانات التجارية والمالية المستخرجة" not in prompt:
        return []
    awards: list[dict[str, Any]] = []
    row = re.compile(
        r"^\|\s*(?P<subject>[^|]+?)\s*\|\s*(?P<claimed>[^|]+?)\s*\|\s*(?P<ack>[^|]+?)\s*\|"
        r"\s*(?P<awarded>[^|]+?)\s*\|\s*(?P<currency>[^|]+?)\s*\|",
        re.MULTILINE,
    )
    for match in row.finditer(prompt):
        subject = match.group("subject").strip()
        if subject in {"البند", "**الإجمالي**"} or subject.startswith("---"):
            continue
        ack = _mock_amount(match.group("ack"))
        claimed = _mock_amount(match.group("claimed"))
        amount = ack if ack is not None else claimed
        if amount is None:
            continue
        awards.append(
            {
                "decision": "إلزام",
                "subject": subject,
                "amount": amount,
                "currency": match.group("currency").strip() or "YER",
                "detail": f"إلزام المدعى عليه بأداء مبلغ {amount:g} بموجب النصوص المستشهد بها.",
                "legal_basis": basis,
            }
        )
        if len(awards) >= 5:
            break
    return awards


def _mock_amount(value: str) -> float | None:
    value = value.strip().replace(",", "").replace("**", "")
    if not value or value in {"—", "-"}:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _first_match(text: str, pattern: str) -> str | None:
    match = re.search(pattern, text)
    return match.group(1).strip() if match else None


def _case_field(prompt: str, label: str) -> str | None:
    """Read a ``- <label>: <value>`` line from the rendered case block.

    Anchoring to the start of a line avoids matching a party name that merely
    appears inside prose such as «... ضد المدعى عليه أحمد ...».
    """
    match = re.search(rf"^-\s*{re.escape(label)}[:：]\s*(.+)$", prompt, re.MULTILINE)
    if not match:
        return None
    value = match.group(1).strip()
    return None if value in {"", "—", "-"} else value


# ---------------------------------------------------------------------------
# Hosted providers
# ---------------------------------------------------------------------------
class OpenAIProvider:
    """OpenAI Chat Completions (also serves any OpenAI-compatible gateway)."""

    name = "openai"

    def __init__(self, *, base_url: str | None = None, name: str = "openai", api_key: str | None = None, model: str | None = None) -> None:
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise LLMError("مكتبة openai غير مثبتة", details="pip install openai") from exc
        resolved_api_key = api_key or settings.llm_api_key
        if not resolved_api_key:
            raise LLMError("مزود النموذج يتطلب مفتاح API صالحاً")
        self.name = name
        self.model = model or settings.llm_model
        self._client = AsyncOpenAI(
            api_key=resolved_api_key,
            base_url=base_url or settings.llm_base_url or None,
            timeout=settings.llm_timeout_seconds,
        )

    async def complete(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        json_mode: bool = True,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> Completion:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}]
            + [{"role": m.role, "content": m.content} for m in messages],
            "temperature": settings.llm_temperature if temperature is None else temperature,
            "max_tokens": max_tokens or settings.llm_max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if settings.llm_chat_template_kwargs:
            # OpenAI SDK forwards extra_body fields verbatim to compatible gateways.
            payload["extra_body"] = {
                "chat_template_kwargs": settings.llm_chat_template_kwargs
            }
        if timeout is not None:
            # Bounds this attempt only. The client's own timeout is the ceiling
            # for a call with no budget; the chain passes what is left of the
            # call's wall-clock budget so retries cannot stack up.
            payload["timeout"] = timeout
        try:
            response = await self._client.chat.completions.create(**payload)
        except Exception as exc:
            raise LLMError("فشل استدعاء نموذج الذكاء الاصطناعي", details=str(exc)) from exc

        text = response.choices[0].message.content or ""
        usage = getattr(response, "usage", None)
        return Completion(
            text=text,
            data=parse_json_response(text) if json_mode else None,
            model=response.model,
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
            provider=self.name,
        )


class AnthropicProvider:
    name = "anthropic"

    def __init__(self) -> None:
        try:
            from anthropic import AsyncAnthropic
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise LLMError("مكتبة anthropic غير مثبتة", details="pip install anthropic") from exc
        if not settings.llm_api_key:
            raise LLMError("LLM_PROVIDER=anthropic يتطلب LLM_API_KEY")
        self.model = settings.llm_model
        self._client = AsyncAnthropic(
            api_key=settings.llm_api_key, timeout=settings.llm_timeout_seconds
        )
        self._accepts_temperature = _accepts(self._client.messages.create, "temperature")

    async def complete(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        json_mode: bool = True,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> Completion:
        system_prompt = system
        if json_mode:
            system_prompt += "\n\nأخرج الإجابة ككائن JSON صالح فقط، دون أي نص آخر."
        payload = {
            "model": self.model,
            "system": system_prompt,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "max_tokens": max_tokens or settings.llm_max_tokens,
            "temperature": settings.llm_temperature if temperature is None else temperature,
        }
        if not self._accepts_temperature:
            payload.pop("temperature")
        if timeout is not None:
            payload["timeout"] = timeout
        try:
            response = await self._client.messages.create(**payload)
        except Exception as exc:
            raise LLMError("فشل استدعاء نموذج الذكاء الاصطناعي", details=str(exc)) from exc

        text = "".join(
            block.text for block in response.content if getattr(block, "type", "") == "text"
        )
        usage = getattr(response, "usage", None)
        return Completion(
            text=text,
            data=parse_json_response(text) if json_mode else None,
            model=response.model,
            prompt_tokens=getattr(usage, "input_tokens", 0) or 0,
            completion_tokens=getattr(usage, "output_tokens", 0) or 0,
            provider=self.name,
        )


def build_llm_provider() -> LLMProvider:
    provider = settings.llm_provider
    if provider == "openai":
        return _maybe_with_fallback(OpenAIProvider(), "openai")
    if provider == "openai_compatible":
        return _maybe_with_fallback(
            OpenAIProvider(base_url=settings.llm_base_url, name="openai_compatible"),
            "openai_compatible",
        )
    if provider == "gemini":
        if not settings.gemini_api_key:
            raise LLMError("LLM_PROVIDER=gemini يتطلب GEMINI_API_KEY")
        return _maybe_with_fallback(
            OpenAIProvider(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                name="gemini",
                api_key=settings.gemini_api_key,
                model=settings.gemini_llm_model,
            ),
            "gemini",
        )
    if provider == "anthropic":
        return _maybe_with_fallback(AnthropicProvider(), "anthropic")
    return MockLLMProvider()


class FallbackLLMProvider:
    """Wraps a hosted provider and falls back to the offline reasoner.

    The platform must keep working with no internet: a deployed court can lose
    its connection, and a request must not fail with a 502 when the deterministic
    engine is right there. When the hosted model is unreachable (connection
    error, DNS failure, timeout) the offline provider answers instead, using only
    the retrieved statutes it is handed, so the draft stays grounded. The
    provider name becomes ``"<hosted>+offline"`` so a caller can tell that a
    response was produced without the hosted model.

    A model *error* (a 4xx from a reachable provider - bad key, bad request) is
    still raised: silently masking a misconfiguration would hide a real fault.
    """

    def __init__(self, primary: LLMProvider, fallback: LLMProvider | None = None) -> None:
        self._primary = primary
        self._fallback = fallback or MockLLMProvider()
        self.name = f"{primary.name}+offline"
        self.model = primary.model

    async def complete(
        self,
        *,
        system: str,
        messages: Sequence[ChatMessage],
        json_mode: bool = True,
        max_tokens: int | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
    ) -> Completion:
        try:
            return await self._primary.complete(
                system=system,
                messages=messages,
                json_mode=json_mode,
                max_tokens=max_tokens,
                temperature=temperature,
                timeout=timeout,
            )
        except LLMError as exc:
            if not is_offline_failure(exc):
                raise
            logger.warning(
                "hosted LLM unreachable, using the offline reasoner",
                extra={"provider": self._primary.name, "error": error_text(exc)[:200]},
            )
        completion = await self._fallback.complete(
            system=system,
            messages=messages,
            json_mode=json_mode,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout=timeout,
        )
        completion.provider = self.name
        return completion


def is_offline_failure(exc: Exception) -> bool:
    """True when the provider could not be reached at all (not a model error).

    Covers DNS/connection failures, read timeouts and an unknown-host error.
    A reachable provider that rejects the request (an HTTP status was returned)
    is *not* an offline failure, even if the transport library wrapped it.
    """
    text = error_text(exc)
    if STATUS_RE.search(text):
        return False
    return bool(OFFLINE_RE.search(text))


OFFLINE_RE = re.compile(
    r"(connection\s*error|connection\s*refused|name\s*or\s*service\s*not\s*known|"
    r"nodename\s*nor\s*servname|temporary\s*failure\s*in\s*name\s*resolution|"
    r"failed\s*to\s*establish|max\s*retries|apiconnectionerror|"
    r"getaddrinfo|unreachable|network\s*is\s*unreachable|"
    r"timed?\s*out|timeout)",
    re.IGNORECASE,
)


def _maybe_with_fallback(provider: LLMProvider, name: str) -> LLMProvider:
    """Wrap a hosted provider unless the offline fallback was switched off."""
    if not settings.llm_offline_fallback:
        return provider
    logger.info("hosted LLM wrapped with offline fallback", extra={"provider": name})
    return FallbackLLMProvider(provider)


llm_provider: LLMProvider = build_llm_provider()
