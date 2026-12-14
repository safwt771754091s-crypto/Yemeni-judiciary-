"""Tests for the bounded unified-agent runtime."""
from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

from app.services import agent_runtime


def test_capability_status_does_not_claim_unconfigured_integrations(monkeypatch):
    monkeypatch.setattr(
        agent_runtime,
        "ocr_status",
        lambda: {"available": False, "engines": []},
    )
    result = agent_runtime.capability_status()
    capabilities = {item["id"]: item for item in result["capabilities"]}
    assert capabilities["diagnostics"]["available"] is True
    assert capabilities["document_extraction"]["available"] is False
    assert capabilities["repository_inventory"]["available"] is True
    assert capabilities["autonomous_code_repair"]["available"] is False
    assert result["constraints"]["final_judgment_authority"] is False
    assert result["constraints"]["case_record_mutations"] is False

@pytest.mark.asyncio
async def test_legal_search_returns_retrieved_articles_without_writing(monkeypatch):
    async def retrieve(payload):
        assert payload.query == "قانون الإثبات"
        return [SimpleNamespace(model_dump=lambda **kwargs: {"article_label": "المادة 26"})]

    monkeypatch.setattr(agent_runtime.retrieval_service, "retrieve", retrieve)
    result = await agent_runtime.execute_task(
        agent_runtime.AgentTask(operation="legal_search", query="قانون الإثبات")
    )
    assert result["count"] == 1
    assert result["results"][0]["article_label"] == "المادة 26"
    assert "التحقق" in result["notice"]

@pytest.mark.asyncio
async def test_unknown_operation_is_rejected():
    with pytest.raises(ValueError, match="غير مسموح"):
        await agent_runtime.execute_task(
            agent_runtime.AgentTask(operation="production_deploy")
        )

@pytest.mark.asyncio
async def test_classification_requires_substantive_text():
    with pytest.raises(ValueError, match="20 حرفاً"):
        await agent_runtime.execute_task(
            agent_runtime.AgentTask(operation="case_classification", case_text="دعوى")
        )

@pytest.mark.asyncio
async def test_public_github_inventory_returns_metadata_only(monkeypatch):
    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return [{
                "name": "ocr-services",
                "full_name": "safwt771754091s-crypto/ocr-services",
                "html_url": "https://github.com/safwt771754091s-crypto/ocr-services",
                "visibility": "public",
                "default_branch": "main",
                "language": "Python",
                "license": {"spdx_id": "MIT"},
                "updated_at": "2026-12-01T00:00:00Z",
                "archived": False,
                "fork": False,
            }]

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(agent_runtime.httpx, "AsyncClient", FakeClient)
    result = await agent_runtime.execute_task(
        agent_runtime.AgentTask(operation="repository_inventory")
    )
    assert result["count"] == 1
    assert result["repositories"][0]["license"] == "MIT"
    assert result["scope"] == "metadata_only_no_source_download_no_code_execution"

@pytest.mark.asyncio
async def test_document_extraction_accepts_arabic_filename(monkeypatch):
    fake_result = SimpleNamespace(
        filename="محضر جلسة.txt",
        ok=True,
        text="نص المحضر",
        char_count=9,
        page_count=1,
        used_ocr=False,
        pages=[],
        warnings=[],
        error=None,
    )

    monkeypatch.setattr(agent_runtime, "extract_from_bytes", lambda *args: fake_result)
    monkeypatch.setattr(agent_runtime, "ocr_status", lambda: {"available": True})
    result = await agent_runtime.execute_task(
        agent_runtime.AgentTask(
            operation="document_extraction",
            filename="محضر جلسة.txt",
            file_base64=base64.b64encode(b"test").decode("ascii"),
        )
    )
    assert result["ok"] is True
    assert result["persisted"] is False

@pytest.mark.asyncio
async def test_case_classification_serializes_existing_result_contract(monkeypatch):
    class Classification:
        requires_review = False
        criminal_flag = False
        confidence = 0.82

        def model_dump(self):
            return {"case_type": "مدني", "confidence": 0.82}

    monkeypatch.setattr(
        agent_runtime.intake_service,
        "classify",
        lambda text, **kwargs: Classification(),
    )
    result = await agent_runtime.execute_task(
        agent_runtime.AgentTask(
            operation="case_classification",
            case_text="وقائع دعوى مدنية بين المدعي والمدعى عليه مع طلب إلزام بالسداد",
        )
    )
    assert result["classification"]["case_type"] == "مدني"
    assert "extracted_case_details" in result
    assert "required_human_review" in result
    assert "لا يصدر حكماً" in result["notice"]
