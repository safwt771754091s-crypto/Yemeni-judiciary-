from __future__ import annotations

import pytest

from app.core.errors import LLMError
from app.llm import provider as provider_module


def test_gemini_provider_uses_google_key_endpoint_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeOpenAIProvider:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)
            self.name = "gemini"
            self.model = "gemini-2.5-flash"

    monkeypatch.setattr(provider_module.settings, "llm_provider", "gemini")
    monkeypatch.setattr(provider_module.settings, "gemini_api_key", "test-google-key")
    monkeypatch.setattr(provider_module.settings, "gemini_llm_model", "gemini-2.5-flash")
    monkeypatch.setattr(provider_module.settings, "llm_offline_fallback", False)
    monkeypatch.setattr(provider_module, "OpenAIProvider", FakeOpenAIProvider)

    provider = provider_module.build_llm_provider()

    assert provider.name == "gemini"
    assert captured == {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "name": "gemini",
        "api_key": "test-google-key",
        "model": "gemini-2.5-flash",
    }


def test_gemini_provider_requires_gemini_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_module.settings, "llm_provider", "gemini")
    monkeypatch.setattr(provider_module.settings, "gemini_api_key", None)

    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        provider_module.build_llm_provider()
