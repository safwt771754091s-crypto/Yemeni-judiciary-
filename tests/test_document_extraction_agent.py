"""Regression test: preserve actionable OCR provider failures on PDF pages."""
from __future__ import annotations

import pymupdf

from app.services import document_extraction


def test_pdf_page_ocr_preserves_provider_429(monkeypatch):
    class FakePage:
        def get_pixmap(self, **kwargs):
            return object()

    monkeypatch.setattr(document_extraction, "_pixmap_to_image", lambda pixmap: object())

    def fail_ocr(image):
        raise RuntimeError("Gemini Vision OCR returned HTTP 429: quota exceeded")

    monkeypatch.setattr(document_extraction, "_ocr_image", fail_ocr)
    errors: list[str] = []
    text = document_extraction._ocr_pdf_page(FakePage(), pymupdf, errors)

    assert text == ""
    assert errors
    assert "HTTP 429" in errors[0]
    assert "quota exceeded" in errors[0]
