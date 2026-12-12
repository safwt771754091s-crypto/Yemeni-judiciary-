"""Readiness must fail closed when durable PostgreSQL is unavailable."""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.api.v1.routes import health as health_route
from app.core.config import settings


@pytest.mark.asyncio
async def test_readiness_is_not_ready_without_database(monkeypatch):
    monkeypatch.setattr(type(settings), "database_enabled", property(lambda self: False))
    monkeypatch.setattr(health_route.database, "healthy", AsyncMock(return_value=False))

    result = await health_route.readiness()

    assert result["status"] == "not_ready"
    assert result["database"]["configured"] is False
    assert result["database"]["connected"] is False


@pytest.mark.asyncio
async def test_readiness_is_degraded_when_configured_database_is_unreachable(monkeypatch):
    monkeypatch.setattr(type(settings), "database_enabled", property(lambda self: True))
    monkeypatch.setattr(health_route.database, "healthy", AsyncMock(return_value=False))

    result = await health_route.readiness()

    assert result["status"] == "degraded"
    assert result["database"]["configured"] is True
    assert result["database"]["connected"] is False


@pytest.mark.asyncio
async def test_readiness_is_ready_only_when_database_is_reachable(monkeypatch):
    monkeypatch.setattr(type(settings), "database_enabled", property(lambda self: True))
    monkeypatch.setattr(health_route.database, "healthy", AsyncMock(return_value=True))

    result = await health_route.readiness()

    assert result["status"] == "ready"
    assert result["database"]["configured"] is True
    assert result["database"]["connected"] is True
