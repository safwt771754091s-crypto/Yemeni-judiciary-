"""Honesty of the readiness signal.

A judgment draft can come from two very different sources: a hosted legal model
that read the file, or the deterministic offline reasoner that fills a schema
from the retrieved text. The second is useful for development and for demos,
but it performs no legal analysis. Marking such a case "judgment_ready" tells a
judge that the work is done when it is not, so the status must degrade to
"under_review" and the warning must say why.

These tests run the real submit path against the offline reasoner that the test
environment uses.
"""
from __future__ import annotations

import httpx
import pytest

from app.llm.validator import is_offline_output
from app.main import app
from app.services.auth import auth_service


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def auth_headers(client) -> dict[str, str]:
    await auth_service.ensure_owner()
    response = await client.post(
        "/api/v1/auth/login", json={"username": "owner", "password": "Owner@Yemen2026"}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


class TestOfflineDetection:
    def test_mock_provider_is_detected(self):
        class Result:
            provider = "mock"
            model = "mock-legal-reasoner"

        assert is_offline_output(Result()) is True

    def test_mock_model_name_is_detected_even_when_relabelled(self):
        """FallbackLLMProvider stamps its own name, so the model must decide."""

        class Result:
            provider = "openai"
            model = "mock-legal-reasoner"

        assert is_offline_output(Result()) is True

    def test_hosted_completion_is_not_flagged(self):
        class Result:
            provider = "openai"
            model = "gpt-4o"

        assert is_offline_output(Result()) is False

    def test_missing_attributes_are_not_flagged(self):
        assert is_offline_output(object()) is False


async def test_offline_draft_does_not_mark_the_case_ready(
    seeded_store, sample_case_payload, client, auth_headers
):
    response = await client.post(
        "/api/v1/cases/submit", json=sample_case_payload, headers=auth_headers
    )
    assert response.status_code == 201, response.text
    body = response.json()

    assert body["judgment_id"], "the draft is still produced and stored"
    assert body["case"]["status"] == "under_review"
    assert body["model"].startswith("mock")

    explained = any("المحرك الاحتياطي" in warning for warning in body["warnings"])
    assert explained, "the reviewer must be told no model analysed the file"


async def test_offline_draft_is_labelled_in_the_stored_judgment(
    seeded_store, sample_case_payload, client, auth_headers
):
    response = await client.post(
        "/api/v1/cases/submit", json=sample_case_payload, headers=auth_headers
    )
    body = response.json()
    case_id = body["case"]["id"]
    judgment_id = body["judgment_id"]

    detail = await client.get(
        f"/api/v1/cases/{case_id}/judgments/{judgment_id}", headers=auth_headers
    )
    assert detail.status_code == 200
    payload = detail.json()
    warnings = payload.get("warnings") or []
    assert any("المحرك الاحتياطي" in warning for warning in warnings), (
        "a stored draft must carry the offline warning with it"
    )
    assert "mock-legal-reasoner" in payload["markdown_ar"]
