"""Tests for the read-only operational agent."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import agent_ops


@pytest.mark.asyncio
async def test_diagnostics_never_claims_gemini_quota_is_valid(monkeypatch):
    async def healthy():
        return True

    monkeypatch.setattr(agent_ops.database, "healthy", healthy)
    monkeypatch.setattr(agent_ops, "settings", SimpleNamespace(
        database_enabled=True, ocr_enabled=True, llm_provider="mock",
        llm_offline_fallback=True,
    ))
    monkeypatch.setattr(
        agent_ops,
        "ocr_status",
        lambda: {
            "enabled": True,
            "available": True,
            "engines": ["gemini-vision"],
            "languages": [],
        },
    )
    result = await agent_ops.run_diagnostics()
    finding = next(item for item in result["findings"] if item["code"] == "OCR_SINGLE_PROVIDER")
    assert "لا يثبت" in finding["detail"]
    assert result["safety"]["automatic_changes"] is False
    assert result["safety"]["database_mutations"] is False


@pytest.mark.asyncio
async def test_diagnostics_flags_missing_durable_database_and_ocr(monkeypatch):
    async def unhealthy():
        return False

    monkeypatch.setattr(agent_ops.database, "healthy", unhealthy)
    monkeypatch.setattr(agent_ops, "settings", SimpleNamespace(
        database_enabled=False, ocr_enabled=True, llm_provider="mock",
        llm_offline_fallback=True,
    ))
    monkeypatch.setattr(
        agent_ops,
        "ocr_status",
        lambda: {"enabled": True, "available": False, "engines": [], "languages": []},
    )
    result = await agent_ops.run_diagnostics()
    codes = {item["code"] for item in result["findings"]}
    assert {"DATABASE_NOT_CONFIGURED", "OCR_ENGINE_UNAVAILABLE"} <= codes
    assert result["status"] == "critical"
