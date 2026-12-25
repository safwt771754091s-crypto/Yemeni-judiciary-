"""Tests for the authenticated Cloudflare Workers AI Arabic OCR transport."""
from __future__ import annotations

import json

from PIL import Image

from app.core.config import settings
from app.services import document_extraction


def _configure_worker(monkeypatch):
    monkeypatch.setattr(settings, "intake_queue_worker_url", "https://yemeni-judiciary-intake.albyysks.workers.dev")
    monkeypatch.setattr(settings, "intake_queue_token", "test-token")
    monkeypatch.setattr(settings, "ocr_service_timeout_seconds", 7)


def test_remote_ocr_posts_jpeg_to_cloudflare_worker_with_bearer_auth(monkeypatch):
    _configure_worker(monkeypatch)
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps({"text": "محكمة مأرب", "engine": "cloudflare-workers-ai-moondream"}).encode()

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
    assert captured["url"] == "https://yemeni-judiciary-intake.albyysks.workers.dev/ocr-image"
    assert captured["authorization"] == "Bearer test-token"
    assert captured["content_type"] == "image/jpeg"
    assert captured["body"].startswith(b"\\xff\\xd8")
    assert captured["timeout"] == 7


def test_remote_ocr_timeout_is_bounded_to_sixty_seconds(monkeypatch):
    _configure_worker(monkeypatch)
    monkeypatch.setattr(settings, "ocr_service_timeout_seconds", 300)
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps({"text": "نص قانوني"}).encode()

    def fake_urlopen(request, timeout):
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    image = Image.new("RGB", (80, 40), "white")
    try:
        assert document_extraction._remote_ocr_image(image) == "نص قانوني"
    finally:
        image.close()

    assert captured["timeout"] == 60


def test_cloudflare_workers_ai_is_reported_as_available_engine(monkeypatch):
    monkeypatch.setattr(settings, "ocr_enabled", True)
    _configure_worker(monkeypatch)
    monkeypatch.setattr(document_extraction, "_tesseract_available", lambda: False)
    monkeypatch.setattr(
        document_extraction,
        "_remote_ocr_health",
        lambda: {"configured": True, "available": True, "engine": "cloudflare-workers-ai-moondream"},
    )

    status = document_extraction.ocr_status()

    assert status["available"] is True
    assert status["engines"] == ["cloudflare-workers-ai"]
    assert status["provider"] == "cloudflare-workers-ai"


def test_configured_but_unreachable_cloudflare_worker_is_not_ready(monkeypatch):
    monkeypatch.setattr(settings, "ocr_enabled", True)
    _configure_worker(monkeypatch)
    monkeypatch.setattr(document_extraction, "_tesseract_available", lambda: False)
    monkeypatch.setattr(
        document_extraction,
        "_remote_ocr_health",
        lambda: {"configured": True, "available": False, "error": "TimeoutError"},
    )

    status = document_extraction.ocr_status()

    assert status["available"] is False
    assert status["engines"] == []
    assert status["configured_engines"] == ["cloudflare-workers-ai (غير مستجيب)"]


def test_cloudflare_ocr_failure_does_not_fall_back_to_gemini(monkeypatch):
    _configure_worker(monkeypatch)
    monkeypatch.setattr(document_extraction, "_tesseract_available", lambda: False)
    monkeypatch.setattr(
        document_extraction, "_remote_ocr_image",
        lambda image: (_ for _ in ()).throw(TimeoutError("worker timed out")),
    )
    monkeypatch.setattr(
        document_extraction, "_gemini_ocr_image",
        lambda image: (_ for _ in ()).throw(AssertionError("Gemini must not be called")),
    )

    try:
        document_extraction._ocr_image("page-image")
    except RuntimeError as exc:
        assert "worker timed out" in str(exc)
    else:
        raise AssertionError("unavailable Cloudflare OCR must fail visibly")


def test_cloudflare_workers_ai_precedes_local_tesseract(monkeypatch):
    _configure_worker(monkeypatch)
    monkeypatch.setattr(document_extraction, "_tesseract_available", lambda: True)
    calls = []
    monkeypatch.setattr(
        document_extraction, "_remote_ocr_image",
        lambda image: calls.append("cloudflare") or "نص قضائي قرأه نموذج الرؤية",
    )
    monkeypatch.setattr(
        "pytesseract.image_to_string",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Cloudflare must run first")),
    )

    assert document_extraction._ocr_image("page-image") == "نص قضائي قرأه نموذج الرؤية"
    assert calls == ["cloudflare"]


def test_cloudflare_failure_uses_local_tesseract_when_available(monkeypatch):
    _configure_worker(monkeypatch)
    monkeypatch.setattr(document_extraction, "_tesseract_available", lambda: True)
    monkeypatch.setattr(
        document_extraction, "_remote_ocr_image",
        lambda image: (_ for _ in ()).throw(TimeoutError("Cloudflare unavailable")),
    )
    fallback_text = "هذا نص عربي تجريبي طويل بما يكفي لاختبار عمل محرك تيسراكت المحلي عند تعذر محرك الرؤية. " * 2
    monkeypatch.setattr("pytesseract.image_to_string", lambda *args, **kwargs: fallback_text)

    assert document_extraction._ocr_image("page-image") == fallback_text
