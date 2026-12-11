"""Deployment-environment detection must not silently disable production guards."""
from __future__ import annotations

import pytest

from app.core.config import Settings


def test_vercel_production_environment_enables_production_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("VERCEL_ENV", "production")

    settings = Settings(_env_file=None)

    assert settings.app_env == "production"
    assert settings.is_production


def test_vercel_preview_environment_is_staging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("VERCEL_ENV", "preview")

    assert Settings(_env_file=None).app_env == "staging"


def test_explicit_app_env_takes_precedence_over_vercel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("VERCEL_ENV", "production")

    assert Settings(_env_file=None).app_env == "test"


def test_local_environment_remains_development(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)

    assert Settings(_env_file=None).app_env == "development"
