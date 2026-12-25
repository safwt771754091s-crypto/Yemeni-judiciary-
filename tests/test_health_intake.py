"""Readiness contract tests for the Cloudflare Workers AI intake worker."""
from __future__ import annotations

from typing import ClassVar

import pytest

from app.api.v1.routes import health


class _Response:
    def __init__(self, payload: dict):
        self.is_success = True
        self.status_code = 200
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _Client:
    payload: ClassVar[dict] = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, _url: str, **kwargs):
        return _Response(self.payload)


@pytest.mark.asyncio
async def test_intake_readiness_accepts_configured_cloudflare_ai_worker(monkeypatch):
    monkeypatch.setattr(health.settings, "intake_queue_worker_url", "https://worker.example")
    monkeypatch.setattr(health.settings, "intake_queue_token", "test-token")
    monkeypatch.setattr(health.httpx, "AsyncClient", _Client)
    _Client.payload = {
        "status": "ready",
        "queue_binding": True,
        "r2_binding": True,
        "ai_binding": True,
        "auth_configured": True,
        "callback_configured": True,
        "callback_target_valid": True,
        "ocr_dispatch": "cloudflare-workers-ai-moondream",
    }

    result = await health._intake_worker_status()

    assert result["available"] is True
    assert result["ocr_dispatch"] == "cloudflare-workers-ai-moondream"
    assert result["ai_binding"] is True


@pytest.mark.asyncio
async def test_intake_readiness_rejects_missing_required_binding(monkeypatch):
    monkeypatch.setattr(health.settings, "intake_queue_worker_url", "https://worker.example")
    monkeypatch.setattr(health.settings, "intake_queue_token", "test-token")
    monkeypatch.setattr(health.httpx, "AsyncClient", _Client)
    _Client.payload = {
        "status": "ready",
        "queue_binding": True,
        "r2_binding": True,
        "ai_binding": True,
        "auth_configured": True,
        "callback_configured": False,
        "callback_target_valid": False,
        "ocr_dispatch": "cloudflare-workers-ai-moondream",
    }

    result = await health._intake_worker_status()

    assert result["available"] is False
    assert result["callback_configured"] is False


@pytest.mark.asyncio
async def test_intake_readiness_rejects_invalid_callback_target(monkeypatch):
    monkeypatch.setattr(health.settings, "intake_queue_worker_url", "https://worker.example")
    monkeypatch.setattr(health.settings, "intake_queue_token", "test-token")
    monkeypatch.setattr(health.httpx, "AsyncClient", _Client)
    _Client.payload = {
        "status": "ready",
        "queue_binding": True,
        "r2_binding": True,
        "ai_binding": True,
        "auth_configured": True,
        "callback_configured": True,
        "callback_target_valid": False,
        "ocr_dispatch": "cloudflare-workers-ai-moondream",
    }

    result = await health._intake_worker_status()

    assert result["available"] is False
    assert result["callback_target_valid"] is False

@pytest.mark.asyncio
async def test_intake_readiness_rejects_missing_ai_binding(monkeypatch):
    monkeypatch.setattr(health.settings, "intake_queue_worker_url", "https://worker.example")
    monkeypatch.setattr(health.settings, "intake_queue_token", "test-token")
    monkeypatch.setattr(health.httpx, "AsyncClient", _Client)
    _Client.payload = {
        "status": "ready",
        "queue_binding": True,
        "r2_binding": True,
        "ai_binding": False,
        "auth_configured": True,
        "callback_configured": True,
        "callback_target_valid": True,
        "ocr_dispatch": "cloudflare-workers-ai-moondream",
    }

    result = await health._intake_worker_status()

    assert result["available"] is False
    assert result["ai_binding"] is False
