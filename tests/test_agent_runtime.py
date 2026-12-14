"""Tests for the bounded unified-agent runtime."""
from __future__ import annotations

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
    assert capabilities["repository_inventory"]["available"] is False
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
