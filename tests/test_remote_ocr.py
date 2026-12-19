"""Tests for the authenticated remote Arabic OCR transport."""
from __future__ import annotations

import json

from PIL import Image

from app.core.config import settings
from app.services import document_extraction


def test_remote_ocr_posts_image_with_bearer_auth(monkeypatch):
    monkeypatch.setattr(settings, "ocr_service_url", "https://private-ocr.example")
    monkeypatch.setattr(settings, "ocr_service_token", "test-token")
    monkeypatch.setattr(settings, "ocr_service_timeout_seconds", 7)
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps({"text": "محكمة مأرب"}).encode()

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["authorization"] = request.get_header("Authorization")
        captured["content_type"] = request.get_header("Content-type")
        captured["body"] = request.data
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    image = Image.new("RGB", (80, 40), "white")
    try:
        text = document_extraction._remote_ocr_image(image)
    finally:
        image.close()

    assert text == "محكمة مأرب"
    assert captured["url"] == "https://private-ocr.example/v1/ocr"
    assert captured["authorization"] == "Bearer test-token"
    assert "multipart/form-data" in captured["content_type"]
    assert b"filename=\"page.png\"" in captured["body"]
    assert captured["timeout"] == 7


def test_remote_ocr_is_counted_as_available_engine(monkeypatch):
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_service_url", "https://private-ocr.example")
    monkeypatch.setattr(settings, "ocr_service_token", "test-token")
    monkeypatch.setattr(document_extraction, "_tesseract_available", lambda: False)
    monkeypatch.setattr(document_extraction, "_gemini_available", lambda: False)

    status = document_extraction.ocr_status()

    assert status["available"] is True
    assert "remote-tesseract" in status["engines"]


def test_remote_ocr_failure_falls_back_to_gemini(monkeypatch):
    monkeypatch.setattr(settings, "ocr_service_url", "https://private-ocr.example")
    monkeypatch.setattr(settings, "ocr_service_token", "test-token")
    monkeypatch.setattr(settings, "gemini_api_key", "configured")
    monkeypatch.setattr(settings, "ocr_cloud_fallback_enabled", True)
    monkeypatch.setattr(document_extraction, "_tesseract_available", lambda: False)
    monkeypatch.setattr(
        document_extraction, "_remote_ocr_image",
        lambda image: (_ for _ in ()).throw(TimeoutError("remote timed out")),
    )
    calls = []
    monkeypatch.setattr(
        document_extraction, "_gemini_ocr_image",
        lambda image: calls.append(image) or "نص عربي مستخرج من المستند",
    )

    result = document_extraction._ocr_image("page-image")

    assert result == "نص عربي مستخرج من المستند"
    assert calls == ["page-image"]


def test_remote_ocr_and_gemini_fail_with_both_diagnostics(monkeypatch):
    monkeypatch.setattr(settings, "ocr_service_url", "https://private-ocr.example")
    monkeypatch.setattr(settings, "ocr_service_token", "test-token")
    monkeypatch.setattr(settings, "gemini_api_key", "configured")
    monkeypatch.setattr(settings, "ocr_cloud_fallback_enabled", True)
    monkeypatch.setattr(document_extraction, "_tesseract_available", lambda: False)
    monkeypatch.setattr(
        document_extraction, "_remote_ocr_image",
        lambda image: (_ for _ in ()).throw(TimeoutError("remote timed out")),
    )
    monkeypatch.setattr(
        document_extraction, "_gemini_ocr_image",
        lambda image: (_ for _ in ()).throw(RuntimeError("Gemini quota exceeded")),
    )

    try:
        document_extraction._ocr_image("page-image")
    except RuntimeError as exc:
        assert "remote timed out" in str(exc)
        assert "Gemini quota exceeded" in str(exc)
    else:
        raise AssertionError("both provider failures must be visible")
