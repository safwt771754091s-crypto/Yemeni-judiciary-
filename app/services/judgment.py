"""Judgment drafting and Markdown rendering.

Two responsibilities:

* ``JudgmentService`` - drives the judgment chain, validates the result against
  the ``JudgmentDraft`` schema, runs the citation validator, and assembles a
  ``JudgmentDraftEnvelope`` carrying confidence + grounding metadata.
* ``render_markdown`` - renders the structured draft as a formal Yemeni court
  judgment (مسودة حكم) suitable for printing or review by a judge.
"""
from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.core.config import settings
from app.core.errors import GroundingError
from app.core.logging import get_logger
from app.core.money import DEFAULT_CURRENCY, format_money
from app.core.text_utils import format_law_title
from app.llm.chains import build_judgment_chain, build_reasoning_blocks
from app.llm.prompts import build_commercial_block
from app.llm.validator import (
    GroundingReport,
    citation_floor,
    is_offline_output,
    strip_unverified_reasoning,
    validate_citations,
)
from app.schemas.judgment import JudgmentDraft, JudgmentDraftEnvelope

logger = get_logger(__name__)


class JudgmentService:
    def __init__(self) -> None:
        self._chain = build_judgment_chain()

    async def generate(
        self,
        *,
        case: dict[str, Any],
        evidence: list[dict[str, Any]],
        articles: list[dict[str, Any]],
        evidence_analysis: list[dict[str, Any]],
        commercial: Any | None = None,
    ) -> tuple[JudgmentDraftEnvelope, dict[str, Any]]:
        blocks = build_reasoning_blocks(
            case, articles, evidence, evidence_analysis=evidence_analysis
        )
        if commercial is not None and getattr(commercial, "is_commercial", False):
            blocks.insert(1, build_commercial_block(commercial))
        result = await self._chain.run(blocks)

        draft_payload = result.data or {}
        warnings: list[str] = []
        if result.schema_error:
            warnings.append("مخرجات النموذج لم تطابق المخطط المتوقع وتم تصحيحها آلياً.")
        if is_offline_output(result):
            # The draft was produced by the deterministic offline reasoner, not
            # by a legal model. It is structurally valid and useful for a demo,
            # but presenting it as a ready judgment would tell a judge that a
            # machine analysed the case when no analysis happened.
            warnings.append(
                "صدرت هذه المسودة من المحرك الاحتياطي دون نموذج لغوي (LLM). "
                "النتيجة نموذج هيكلي لا تحليل قانوني؛ لا تُعتمد ولا تُعرض كمسودة جاهزة "
                "قبل ضبط مزوّد النموذج في إعدادات الخدمة."
            )

        draft = self._coerce_draft(draft_payload, case)
        # The financial summary is computed deterministically from the case file
        # and the evidence, not read from the model: a figure in a judgment must
        # be traceable, so the model is never the source of an amount.
        if commercial is not None and getattr(commercial, "is_commercial", False):
            draft.financial_summary = commercial.financial_summary
        report = validate_citations(
            (draft.reasoning.cited_articles and [c.model_dump() for c in draft.reasoning.cited_articles]) or [],
            articles,
            # The threshold was hard-coded to 0.0, so any retrieved article —
            # however weakly related — counted as a valid citation and the
            # grounding score read 1.0 whenever anything was retrieved.
            # ``min_citation_score`` was configured but never used; it now gates
            # relevance, scaled to the embedder in use (the offline hashing
            # embedder compresses similarity into a much lower band than a
            # semantic model, so an unscaled floor would reject every article).
            min_similarity=self._citation_floor(),
        )

        # Remove invented citations from the body of the draft.
        verified_labels = {str(c.get("article_label")) for c in report.verified}
        cleaned = strip_unverified_reasoning(draft.model_dump(), verified_labels)
        try:
            draft = JudgmentDraft.model_validate(cleaned)
        except ValidationError as exc:  # pragma: no cover - defensive
            logger.warning("draft cleanup produced invalid model", extra={"error": str(exc)})
        if commercial is not None and getattr(commercial, "is_commercial", False):
            draft.financial_summary = commercial.financial_summary

        grounding = self._grounding_score(report, articles)
        warnings.extend(report.warnings)

        envelope = JudgmentDraftEnvelope(
            draft=draft,
            citations=list(report.verified),
            confidence=self._confidence(draft, evidence_analysis, articles),
            grounding_score=grounding,
            warnings=warnings,
            model=result.model,
            unverified_citations=report.unverified,
        )
        meta = {
            "model": result.model,
            "provider": result.provider,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "schema_error": result.schema_error,
        }
        return envelope, meta

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _citation_floor() -> float:
        """The relevance floor for a citation, on the active embedder's scale."""
        return citation_floor()

    def _coerce_draft(self, payload: dict[str, Any], case: dict[str, Any]) -> JudgmentDraft:
        """Validate the LLM output, filling mandatory fields from the case file."""
        payload = dict(payload or {})
        preamble = payload.get("preamble") if isinstance(payload.get("preamble"), dict) else {}
        # Identity fields are authoritative facts from the case file. The model
        # must never be trusted to name the court, the parties or the case
        # number - a loose generation could otherwise attribute the draft to the
        # wrong court or party.
        for key, value in (
            ("court_name", case.get("court_name") or settings.default_court_name),
            ("case_number", case.get("case_number")),
            ("judge_name", case.get("judge_name")),
            ("circuit", case.get("circuit")),
            ("jurisdiction", case.get("jurisdiction") or settings.jurisdiction),
            ("subject_matter", case.get("subject_matter")),
        ):
            preamble[key] = value
        # Party names are authoritative facts from the case file, exactly like
        # the court and the case number. A model that "recalls" a name - or
        # derives one from the subject matter - must never override the record.
        for role, name_key, details_key in (
            ("plaintiff", "plaintiff_name", "plaintiff_details"),
            ("defendant", "defendant_name", "defendant_details"),
        ):
            party = preamble.get(role)
            party = dict(party) if isinstance(party, dict) else {}
            details = case.get(details_key) or {}
            party["name"] = case.get(name_key) or details.get("name")
            for extra in ("address", "representative", "role"):
                if not party.get(extra) and details.get(extra):
                    party[extra] = details[extra]
            preamble[role] = party
        payload["preamble"] = preamble

        facts = payload.get("facts") if isinstance(payload.get("facts"), dict) else {}
        facts.setdefault("narrative", case.get("facts_summary") or case.get("subject_matter") or "")
        # The claims/defences of record come from the case file, not the model.
        if not facts.get("plaintiff_claims"):
            facts["plaintiff_claims"] = [
                {
                    "title": c.get("title") or "",
                    "description": c.get("description") or "",
                    "amount": c.get("amount"),
                    "currency": c.get("currency"),
                    "supported_by": [],
                }
                for c in (case.get("plaintiff_claims") or [])
            ]
        if not facts.get("defendant_responses"):
            facts["defendant_responses"] = [
                {
                    "claim_ref": r.get("claim_ref"),
                    "response_type": r.get("response_type") or "denial",
                    "description": r.get("description") or "",
                    "legal_basis": list(r.get("legal_basis") or []),
                }
                for r in (case.get("defendant_responses") or [])
            ]
        payload["facts"] = facts

        reasoning = payload.get("reasoning") if isinstance(payload.get("reasoning"), dict) else {}
        reasoning.setdefault("summary", "وحيث إن المحكمة استعرضت عناصر الدعوى وأدلتها.")
        payload["reasoning"] = reasoning

        verdict = payload.get("verdict") if isinstance(payload.get("verdict"), dict) else {}
        if not verdict.get("items"):
            verdict["items"] = [
                {
                    "decision": "قبول",
                    "subject": "قبول الدعوى شكلاً",
                    "detail": "قبول الدعوى شكلاً لاستيفائها أوضاعها الشكلية.",
                    "legal_basis": [],
                }
            ]
        verdict.setdefault("summary", "حكمت المحكمة وفقاً لما بيّنته الأسباب.")
        payload["verdict"] = verdict

        try:
            return JudgmentDraft.model_validate(payload)
        except ValidationError as exc:
            raise GroundingError(
                "تعذّر التحقق من بنية مسودة الحكم المُولَّدة",
                details=exc.errors()[:5],
            ) from exc

    @staticmethod
    def _grounding_score(report: GroundingReport, articles: list[dict[str, Any]]) -> float:
        """How well the draft is grounded in retrieved statutes.

        Two things are measured, and they are different: *support* — the share
        of the draft's citations that resolve to a retrieved article and pass the
        relevance floor (``report.grounding_score``) — and *coverage*, how much
        of the retrieved statute set the draft actually engages with. Only the
        first is a claim about relevance, so it carries most of the weight. The
        previous formula also returned 1.0 whenever anything was retrieved,
        because a citation was never checked for relevance at all.
        """
        if not articles:
            return 0.0
        coverage = min(1.0, len(report.verified) / max(1, min(4, len(articles))))
        return round(0.7 * report.grounding_score + 0.3 * coverage, 3)

    @staticmethod
    def _confidence(
        draft: JudgmentDraft, evidence_analysis: list[dict[str, Any]], articles: list[dict[str, Any]]
    ) -> float:
        if evidence_analysis:
            ev = sum(float(e.get("weight") or 0.0) for e in evidence_analysis) / len(evidence_analysis)
        else:
            ev = 0.0
        corpus = min(1.0, len(articles) / 6)
        steps = min(1.0, len(draft.reasoning.legal_analysis) / 4)
        return round(max(0.0, min(1.0, 0.4 * ev + 0.35 * corpus + 0.25 * steps)), 3)


judgment_service = JudgmentService()


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------
def _money(amount: Any, currency: str | None) -> str:
    if amount is None:
        return ""
    try:
        return format_money(float(amount), currency or DEFAULT_CURRENCY)
    except (TypeError, ValueError):
        return str(amount)


def _citation_field(citation: Any, name: str) -> Any:
    """Read one field from a citation that may be a model or a plain dict.

    ``envelope.citations`` holds ``CitedArticle`` models while the validator
    produces dicts, and the renderer receives both. Reading through one helper
    keeps a model from being treated as a mapping, which raised ``AttributeError``
    at render time — after the draft had already been persisted.
    """
    if isinstance(citation, dict):
        return citation.get(name)
    return getattr(citation, name, None)


def _statute_reference(citation: Any) -> str | None:
    """Render a verified citation as «المادة (146) من القانون المدني رقم (14)».

    The operative part (المنطوق) is the binding part of a judgment: it must
    identify the provision it rests on unambiguously. Yemeni codes reuse article
    numbers — «المادة 355» exists in both the Civil Procedure Code and the
    Commercial Code — so an article number alone does not name a provision.
    Returns ``None`` when the citation carries no usable statute identity, which
    keeps an anonymous «المادة (N)» out of the binding part rather than printing
    a reference nobody can resolve.
    """
    if not citation:
        return None
    label = str(_citation_field(citation, "article_label") or "").strip()
    if not label:
        return None
    law_title = str(_citation_field(citation, "law_title") or "").strip()
    if not law_title:
        return None
    # Yemeni statute titles are self-describing and carry the number and year
    # («... رقم (14) لسنة 2002م»), which is why format_law_title only appends a
    # number when the title lacks it.
    law = format_law_title(law_title, _citation_field(citation, "law_number"))
    return f"{label} من {law}"


def _legal_basis_lines(labels: list[str], citations: list[Any]) -> list[str]:
    """Resolve the labels in a verdict item to full statute references.

    ``strip_unverified_reasoning`` has already reduced ``legal_basis`` to labels
    that survived validation, so every entry here is grounded. A label with no
    matching verified citation is dropped: a ruling must not cite a provision the
    draft cannot produce.

    An article number is not unique across Yemeni codes — «المادة (146)» exists in
    both the Civil Code and the Evidence Law — so a label maps to a *list* of
    citations. Keeping only the last match would bind the ruling to whichever
    statute happened to be verified last, silently discarding the other. Every
    distinct statute behind the label is rendered, in validation order.
    """
    by_label: dict[str, list[Any]] = {}
    for citation in citations:
        key = str(_citation_field(citation, "article_label") or "")
        by_label.setdefault(key, []).append(citation)
    rendered: list[str] = []
    for label in labels:
        for citation in by_label.get(str(label), []):
            reference = _statute_reference(citation)
            if reference and reference not in rendered:
                rendered.append(reference)
    return rendered


def render_markdown(envelope: JudgmentDraftEnvelope, case: dict[str, Any] | None = None) -> str:
    """Render the structured draft as a formal Yemeni judgment (مسودة حكم)."""
    d = envelope.draft
    p, f, r, v = d.preamble, d.facts, d.reasoning, d.verdict
    lines: list[str] = []

    lines.append(f"# {p.court_name}")
    if p.circuit:
        lines.append(f"**{p.circuit}**")
    lines.append("")
    lines.append("## مسودة حكم قضائي")
    lines.append("")
    lines.append("> ⚠️ **مسودة آلية غير مُعتمدة.** هذه المسودة مُولَّدة بمساعدة الذكاء الاصطناعي "
                 "ولا تُعدّ حكماً قضائياً إلا بعد مراجعتها واعتمادها من القاضي المختص.")
    lines.append("")

    # الديباجة
    lines.append("### أولاً: الديباجة")
    lines.append("")
    lines.append(f"باسم الشعب، {p.jurisdiction or settings.jurisdiction}.")
    meta_bits = []
    if p.case_number:
        meta_bits.append(f"رقم القضية: {p.case_number}")
    if p.subject_matter:
        meta_bits.append(f"موضوع الدعوى: {p.subject_matter}")
    if p.judgment_date:
        meta_bits.append(f"تاريخ الجلسة: {p.judgment_date}")
    if meta_bits:
        lines.append(" — ".join(meta_bits) + ".")
    if p.judge_name:
        lines.append(f"برئاسة القاضي: {p.judge_name}.")
    plaintiff = p.plaintiff.get("name") if isinstance(p.plaintiff, dict) else p.plaintiff
    defendant = p.defendant.get("name") if isinstance(p.defendant, dict) else p.defendant
    lines.append(f"المدعي: {plaintiff or '—'}.")
    lines.append(f"المدعى عليه: {defendant or '—'}.")
    if p.attendance:
        lines.append(p.attendance)
    lines.append("")

    # الوقائع
    lines.append("### ثانياً: الوقائع")
    lines.append("")
    if f.narrative:
        lines.append(f.narrative)
        lines.append("")
    if f.plaintiff_claims:
        lines.append("**دعوى المدعي:**")
        lines.append("")
        for index, claim in enumerate(f.plaintiff_claims, start=1):
            amount = f" ({_money(claim.amount, claim.currency)})" if claim.amount else ""
            lines.append(f"{index}. {claim.title}: {claim.description}{amount}")
        lines.append("")
    if f.defendant_responses:
        lines.append("**ردود المدعى عليه:**")
        lines.append("")
        for index, response in enumerate(f.defendant_responses, start=1):
            lines.append(f"{index}. [{response.response_type}] {response.description}")
        lines.append("")
    if f.undisputed_points:
        lines.append("**الوقائع غير المتنازع عليها:** " + "؛ ".join(f.undisputed_points) + ".")
        lines.append("")
    if f.disputed_points:
        lines.append("**نقاط الخلاف:** " + "؛ ".join(f.disputed_points) + ".")
        lines.append("")

    # الملخص المالي التجاري
    fs = getattr(d, "financial_summary", None)
    if fs is not None and fs.lines:
        lines.append("### ثانياً مكرر: الملخص المالي التجاري")
        lines.append("")
        if fs.narrative:
            lines.append(fs.narrative)
            lines.append("")
        lines.append("| البند | المطالب به | المعترف به | المقضي به | العملة |")
        lines.append("|---|---|---|---|---|")
        for line in fs.lines:
            lines.append(
                f"| {line.subject} | {_money(line.claimed_amount, line.currency)} "
                f"| {_money(line.acknowledged_amount, line.currency)} "
                f"| {_money(line.awarded_amount, line.currency)} | {line.currency} |"
            )
        lines.append(
            f"| **الإجمالي** | **{_money(fs.total_claimed, fs.currency)}** "
            f"| **{_money(fs.total_acknowledged, fs.currency)}** "
            f"| **{_money(fs.total_awarded, fs.currency)}** | {fs.currency} |"
        )
        lines.append("")
        if fs.reconciled is False and fs.reconciliation_note:
            lines.append(f"> ⚠️ {fs.reconciliation_note}")
            lines.append("")
        if fs.evidence_kinds:
            lines.append(
                "**المستندات التجارية:** " + "، ".join(k.value for k in fs.evidence_kinds) + "."
            )
            lines.append("")

    # الأسباب والحيثيات
    lines.append("### ثالثاً: الأسباب والحيثيات")
    lines.append("")
    if r.summary:
        lines.append(r.summary)
        lines.append("")
    if r.burden_of_proof:
        lines.append(f"**توزيع عبء الإثبات:** {r.burden_of_proof}")
        lines.append("")
    for step in r.legal_analysis:
        lines.append(f"**{step.step}) {step.question}**")
        lines.append("")
        lines.append(step.analysis)
        lines.append("")
        lines.append(f"*النتيجة:* {step.conclusion}")
        if step.cited_articles:
            lines.append(f"*السند:* {', '.join(step.cited_articles)}")
        lines.append("")
    if r.evidence_analysis:
        lines.append("**تقييم الأدلة:**")
        lines.append("")
        lines.append("| الدليل | مقدمه | التصنيف | الحجية | الوزن | التقييم |")
        lines.append("|---|---|---|---|---|---|")
        for item in r.evidence_analysis:
            lines.append(
                f"| {item.evidence_title} | {item.submitted_by} | {item.proof_category or '—'} "
                f"| {item.admissibility} | {item.weight:.2f} | {item.assessment} |"
            )
        lines.append("")
    if r.defendant_defences_assessment:
        lines.append("**درء الدفوع:**")
        lines.append("")
        for defence in r.defendant_defences_assessment:
            lines.append(f"- {defence}")
        lines.append("")
    if r.cited_articles:
        lines.append("**النصوص القانونية المستند إليها:**")
        lines.append("")
        for citation in r.cited_articles:
            law = format_law_title(citation.law_title, citation.law_number)
            lines.append(f"- **{citation.article_label}** من {law} — {citation.relevance}")
            if citation.quote:
                lines.append(f"  > «{citation.quote.strip()[:600]}»")
        lines.append("")

    # المنطوق
    lines.append("### رابعاً: المنطوق")
    lines.append("")
    if v.summary:
        lines.append(v.summary)
        lines.append("")
    for index, item in enumerate(v.items, start=1):
        amount = f" — {_money(item.amount, item.currency)}" if item.amount else ""
        lines.append(f"**{'أولاً' if index == 1 else 'ثانياً' if index == 2 else 'ثالثاً' if index == 3 else f'{index})'}** "
                     f"{item.decision} {item.subject}: {item.detail}{amount}")
        basis = _legal_basis_lines(item.legal_basis, envelope.citations)
        if basis:
            lines.append("  *السند القانوني:* " + "؛ ".join(basis))
        elif item.legal_basis:
            # The item cited provisions the draft cannot resolve to a statute.
            lines.append("  *السند القانوني:* لم يتعيّن — الاستشهادات غير مُسنَدة إلى نص مُتحقَّق منه.")
        lines.append("")
    if v.costs:
        lines.append(f"**المصاريف:** {v.costs}")
        lines.append("")
    if v.appeal_deadline:
        lines.append(f"**ميعاد الطعن:** {v.appeal_deadline}")
        lines.append("")

    # Footer / provenance
    lines.append("---")
    lines.append("")
    lines.append("**بيانات إسناد المسودة (Grounding)**")
    lines.append("")
    lines.append(f"- درجة الإسناد إلى النصوص المسترجعة: {envelope.grounding_score:.2f}")
    lines.append(f"- درجة الثقة التقديرية: {envelope.confidence:.2f}")
    lines.append(f"- النموذج المستخدم: {envelope.model or '—'}")
    lines.append(f"- عدد المواد المستشهد بها: {len(envelope.citations)}")
    if envelope.unverified_citations:
        lines.append(
            "- استشهادات محذوفة (لا سند لها في النصوص المسترجعة): "
            + ", ".join(envelope.unverified_citations)
        )
    if envelope.warnings:
        lines.append("")
        lines.append("**تحذيرات:**")
        lines.append("")
        for warning in envelope.warnings:
            lines.append(f"- {warning}")
    lines.append("")
    lines.append("*تنبيه: لا يُعتد بهذه المسودة إلا بعد مراجعتها واعتمادها من القاضي المختص.*")
    return "\n".join(lines)
