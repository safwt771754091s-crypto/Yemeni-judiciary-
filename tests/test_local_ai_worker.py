"""Health reporting tests for the self-hosted Nuqta/Tesseract OCR worker."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_worker():
    path = Path(__file__).parents[1] / "services" / "local-ai" / "worker.py"
    spec = importlib.util.spec_from_file_location("judiciary_local_ocr_worker", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_health_reports_nuqta_only_when_model_is_loaded(monkeypatch):
    worker = _load_worker()
    monkeypatch.setattr(worker, "TOKEN", "test-token")
    monkeypatch.setattr(worker, "_ollama_model_ready", lambda: True)
    monkeypatch.setattr(worker, "_ollama_ready", lambda: True)
    monkeypatch.setattr(worker, "_tesseract_ready", lambda: True)

    result = worker.health()

    assert result["ok"] is True
    assert result["engine"] == "nuqta-ollama"
    assert result["model_available"] is True
    assert result["tesseract_fallback_available"] is True


def test_health_reports_tesseract_as_fallback_when_nuqta_is_missing(monkeypatch):
    worker = _load_worker()
    monkeypatch.setattr(worker, "TOKEN", "test-token")
    monkeypatch.setattr(worker, "_ollama_model_ready", lambda: False)
    monkeypatch.setattr(worker, "_ollama_ready", lambda: True)
    monkeypatch.setattr(worker, "_tesseract_ready", lambda: True)

    result = worker.health()

    assert result["ok"] is True
    assert result["engine"] == "tesseract-fallback"
    assert result["primary_engine"] == "nuqta-ollama"
    assert result["model_available"] is False


def test_health_is_not_ready_without_token_or_ocr_engine(monkeypatch):
    worker = _load_worker()
    monkeypatch.setattr(worker, "TOKEN", "")
    monkeypatch.setattr(worker, "_ollama_model_ready", lambda: False)
    monkeypatch.setattr(worker, "_ollama_ready", lambda: False)
    monkeypatch.setattr(worker, "_tesseract_ready", lambda: False)

    result = worker.health()

    assert result["ok"] is False
    assert result["engine"] is None
