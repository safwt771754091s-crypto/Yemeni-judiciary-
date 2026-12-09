"""End-to-end pipeline and API tests."""
from __future__ import annotations

import httpx
import pytest

from app.main import app
from app.schemas.case import CaseSubmissionRequest
from app.services.auth import auth_service
from app.services.judgment import render_markdown
from app.services.pipeline import case_pipeline

OWNER = "owner"
OWNER_PW = "Owner@Yemen2026"


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def auth_headers(client) -> dict[str, str]:
    """A bearer token for the seeded owner.

    ``/cases/*`` and ``/ingestion/*`` writes require authentication and a
    permission, so every HTTP test that exercises them must present a real
    token. Logging in (rather than minting a token directly) keeps the tests on
    the same path a browser or an n8n workflow takes.
    """
    await auth_service.ensure_owner()
    response = await client.post(
        "/api/v1/auth/login", json={"username": OWNER, "password": OWNER_PW}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_full_pipeline_produces_grounded_judgment(seeded_store, sample_case_payload):
    request = CaseSubmissionRequest.model_validate(sample_case_payload)
    response = await case_pipeline.submit(request)

    assert response.case.id
    assert response.judgment_id
    assert response.judgment is not None
    assert response.retrieved_articles, "the engine must retrieve Yemeni statutes"
    assert response.judgment_markdown

    draft = response.judgment
    assert draft.verdict.items, "the verdict must contain at least one ruling"
    assert draft.reasoning.summary
    assert draft.preamble.court_name

    # Every citation in the draft must resolve to a retrieved statute.
    retrieved_labels = {
        a["article_label"] for a in response.retrieved_articles
    }
    for citation in draft.reasoning.cited_articles:
        assert citation.article_label in retrieved_labels, (
            f"citation {citation.article_label} was not in the retrieved corpus"
        )

    # Grounding is a claim about relevance, not merely that something was
    # retrieved. In this fixture every citation the draft makes resolves to a
    # retrieved statute, so a fully grounded draft must score exactly 1.0; a
    # weaker bound would pass on a draft that cited nothing relevant.
    assert response.grounding_score == 1.0
    assert len(response.evidence_analysis) == len(sample_case_payload["evidence"])


async def test_markdown_contains_all_four_judgment_sections(seeded_store, sample_case_payload):
    request = CaseSubmissionRequest.model_validate(sample_case_payload)
    response = await case_pipeline.submit(request)
    markdown = response.judgment_markdown or ""

    for heading in ("الديباجة", "الوقائع", "الأسباب والحيثيات", "المنطوق"):
        assert heading in markdown, f"missing section: {heading}"
    assert "مسودة آلية غير مُعتمدة" in markdown
    assert "باسم الشعب" in markdown


async def test_a_repeated_article_number_is_attributed_to_every_code_that_has_it():
    """The verdict must name the statute, and a shared article number is not one statute.

    «المادة (146)» exists in both the Civil Code and the Evidence Law. The verdict
    builder used to index citations by label in a dict, so the last verified
    statute overwrote the earlier one and the ruling was bound to a single,
    arbitrary code. Every distinct statute behind a cited label must appear.
    """
    from app.services.judgment import _legal_basis_lines

    citations = [
        {
            "article_label": "المادة (146)",
            "law_title": "قرار جمهوري بالقانون رقم (21) لسنة 1992م بشأن الإثبات",
            "law_number": "21",
        },
        {
            "article_label": "المادة (146)",
            "law_title": "القانون المدني (قانون المعاملات المدنية) رقم (14) لسنة 2002م",
            "law_number": "14",
        },
    ]

    lines = _legal_basis_lines(["المادة (146)"], citations)

    assert len(lines) == 2, lines
    assert any("الإثبات" in line for line in lines), lines
    assert any("المدني" in line for line in lines), lines
    # Each reference must carry the article, the statute and its number/year.
    for line in lines:
        assert line.startswith("المادة (146) من "), line
        assert "لسنة" in line, line


async def test_pipeline_without_corpus_warns_and_does_not_fabricate(sample_case_payload):
    """With an empty corpus the engine must warn, not invent articles."""
    request = CaseSubmissionRequest.model_validate(sample_case_payload)
    response = await case_pipeline.submit(request)

    assert response.retrieved_articles == []
    assert any("لم يتم العثور على نصوص" in w for w in response.warnings)
    assert response.grounding_score == 0.0
    # Even with no statutes the schema must stay valid.
    assert response.judgment is not None
    assert response.judgment.verdict.items


async def test_writes_require_authentication(
    seeded_store, sample_case_payload, client, monkeypatch
):
    """Unauthenticated writes must be refused, not merely unchecked.

    Regression: ``/cases/submit`` and ``/ingestion/text`` accepted any anonymous
    caller, so anyone who could reach the host could create cases, consume the
    LLM budget and write into the statute corpus. ``/ingestion/stats`` stays
    public because the public pages read it.
    """
    from app.core.config import settings

    # With no n8n secret configured the channel gate is inert, which is exactly
    # the configuration that used to leave these routes open.
    monkeypatch.setattr(settings, "n8n_hmac_secret", None)

    submit = await client.post("/api/v1/cases/submit", json=sample_case_payload)
    assert submit.status_code == 401, submit.text

    ingest = await client.post(
        "/api/v1/ingestion/text",
        json={
            "document": {
                "source_type": "civil_law",
                "title_ar": "قانون اختباري",
                "law_number": "99",
                "promulgation_year": 2020,
            },
            "text": "المادة (1) نص تجريبي.",
        },
    )
    assert ingest.status_code == 401, ingest.text

    stats = await client.get("/api/v1/ingestion/stats")
    assert stats.status_code == 200, "the public stats endpoint must stay open"


async def test_submit_endpoint_over_http(
    seeded_store, sample_case_payload, client, auth_headers
):
    response = await client.post(
        "/api/v1/cases/submit", json=sample_case_payload, headers=auth_headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["judgment_id"]
    assert body["retrieved_articles"]
    assert body["judgment"]["verdict"]["items"]


async def test_submit_rejects_payload_without_claims(
    client, sample_case_payload, auth_headers
):
    payload = {**sample_case_payload, "plaintiff_claims": []}
    response = await client.post(
        "/api/v1/cases/submit", json=payload, headers=auth_headers
    )
    assert response.status_code == 422


async def test_health_and_readiness(client):
    assert (await client.get("/api/v1/health")).status_code == 200
    ready = await client.get("/api/v1/health/ready")
    assert ready.status_code == 200
    body = ready.json()
    assert body["llm"]["provider"]
    assert body["embeddings"]["model"]


async def test_ingestion_and_stats_over_http(client, auth_headers):
    payload = {
        "document": {
            "source_type": "civil_law",
            "title_ar": "قانون اختباري",
            "law_number": "99",
            "promulgation_year": 2020,
        },
        "text": "المادة (1) نص تجريبي أول.\n\nالمادة (2) نص تجريبي ثانٍ.",
    }
    response = await client.post(
        "/api/v1/ingestion/text", json=payload, headers=auth_headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["chunks_created"] >= 2
    assert body["articles_detected"] == 2

    stats = await client.get("/api/v1/ingestion/stats")
    assert stats.status_code == 200
    assert stats.json()["total_articles"] >= 2


async def test_retrieval_endpoint_over_http(seeded_store, client):
    response = await client.post(
        "/api/v1/retrieval/search",
        json={"query": "العقد شريعة المتعاقدين والالتزام بالتنفيذ", "top_k": 5},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] >= 1
    assert body["results"][0]["article_label"]


async def test_case_and_judgment_retrieval_endpoints(
    seeded_store, sample_case_payload, client, auth_headers
):
    submit = await client.post(
        "/api/v1/cases/submit", json=sample_case_payload, headers=auth_headers
    )
    body = submit.json()
    case_id = body["case"]["id"]
    judgment_id = body["judgment_id"]

    case = await client.get(f"/api/v1/cases/{case_id}", headers=auth_headers)
    assert case.status_code == 200
    # The test suite runs against the offline reasoner, which produces a
    # structurally valid draft but no legal analysis. Such a draft must not
    # mark the case ready: the status has to tell a reviewer to look at it.
    assert case.json()["status"] == "needs_review"

    judgments = await client.get(
        f"/api/v1/cases/{case_id}/judgments", headers=auth_headers
    )
    assert judgments.status_code == 200
    assert len(judgments.json()["items"]) == 1

    detail = await client.get(
        f"/api/v1/cases/{case_id}/judgments/{judgment_id}", headers=auth_headers
    )
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["grounding_score"] >= 0
    assert "المنطوق" in detail_body["markdown_ar"]

    approval = await client.post(
        f"/api/v1/cases/{case_id}/judgments/{judgment_id}/approve?decision=approved",
        headers=auth_headers,
    )
    assert approval.status_code == 200
    assert approval.json()["decision"] == "approved"


async def test_missing_case_returns_404(client, auth_headers):
    response = await client.get(
        "/api/v1/cases/00000000-0000-0000-0000-000000000000", headers=auth_headers
    )
    assert response.status_code == 404


def test_render_markdown_is_pure(seeded_store=None):
    """render_markdown must not require a live engine (schema-level smoke test)."""
    from app.schemas.judgment import JudgmentDraftEnvelope

    envelope = JudgmentDraftEnvelope.model_validate(
        {
            "draft": {
                "preamble": {"court_name": "المحكمة الابتدائية", "plaintiff": {"name": "أ"},
                             "defendant": {"name": "ب"}},
                "facts": {"narrative": "وقائع مختصرة"},
                "reasoning": {"summary": "أسباب مختصرة"},
                "verdict": {"summary": "منطوق", "items": [
                    {"decision": "قبول", "subject": "شكلاً", "detail": "قبول الدعوى شكلاً"}
                ]},
            },
            "confidence": 0.5,
            "grounding_score": 0.4,
            "model": "test",
        }
    )
    markdown = render_markdown(envelope)
    assert "الديباجة" in markdown and "المنطوق" in markdown
    assert "أ" in markdown and "ب" in markdown


async def test_party_names_come_from_the_case_file_not_the_model(seeded_store, sample_case_payload):
    """Regression: the model once returned the subject matter as the defendant.

    Party identity is a fact of record. It must be copied from the case file,
    never generated, exactly like the court name and the case number.
    """
    request = CaseSubmissionRequest.model_validate(sample_case_payload)
    response = await case_pipeline.submit(request)

    preamble = response.judgment.preamble
    assert preamble.plaintiff["name"] == sample_case_payload["plaintiff"]["name"]
    assert preamble.defendant["name"] == sample_case_payload["defendant"]["name"]
    assert preamble.defendant["name"] != sample_case_payload["subject_matter"]


async def test_api_response_exposes_citation_provenance(seeded_store, sample_case_payload):
    """Every retrieved article must carry its source and text quality.

    Regression: the response builder hand-picked fields and silently dropped
    source_url, text_quality and verbatim, hiding the provenance the whole
    anti-fabrication design depends on.
    """
    request = CaseSubmissionRequest.model_validate(sample_case_payload)
    response = await case_pipeline.submit(request)

    assert response.retrieved_articles
    for article in response.retrieved_articles:
        assert "text_quality" in article
        assert "source_url" in article
        assert "verbatim" in article
        assert article["content"], "the cited text itself must be returned"


# --------------------------------------------------------------------------- #
# n8n inbound auth contract (regression: the check hashed the token, so a
# correct X-N8N-Secret was always rejected with 401)
# --------------------------------------------------------------------------- #
async def test_submit_accepts_the_configured_n8n_secret(
    seeded_store, sample_case_payload, client, monkeypatch, auth_headers
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "n8n_hmac_secret", "s3cret")
    ok = await client.post(
        "/api/v1/cases/submit",
        json=sample_case_payload,
        headers={**auth_headers, "X-N8N-Secret": "s3cret"},
    )
    assert ok.status_code == 201


async def test_submit_rejects_a_wrong_n8n_secret(
    seeded_store, sample_case_payload, client, monkeypatch, auth_headers
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "n8n_hmac_secret", "s3cret")
    bad = await client.post(
        "/api/v1/cases/submit",
        json=sample_case_payload,
        headers={**auth_headers, "X-N8N-Secret": "nope"},
    )
    assert bad.status_code == 401


async def test_submit_without_the_header_still_works_when_no_secret(
    seeded_store, sample_case_payload, client, monkeypatch, auth_headers
):
    """The header is optional; only a configured secret makes it mandatory.

    A missing secret means no n8n channel is configured, so the channel gate does
    not apply and the caller is judged by its own credentials alone.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "n8n_hmac_secret", None)
    ok = await client.post(
        "/api/v1/cases/submit", json=sample_case_payload, headers=auth_headers
    )
    assert ok.status_code == 201
