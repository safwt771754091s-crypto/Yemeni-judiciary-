from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.errors import LLMError
from app.llm import provider as provider_module


def test_gemini_is_not_a_supported_provider():
    with pytest.raises(ValidationError):
        Settings(llm_provider="gemini")


def test_unsupported_provider_fails_closed(monkeypatch):
    monkeypatch.setattr(provider_module.settings, "llm_provider", "gemini")

    with pytest.raises(LLMError, match="Unsupported LLM_PROVIDER"):
        provider_module.build_llm_provider()
