"""Regression test: preserve actionable OCR provider failures on PDF pages."""
from __future__ import annotations

import pymupdf

from app.services import document_extraction


def test_pdf_page_ocr_preserves_provider_429(monkeypatch):
    class FakeRect:
        width = 612
        height = 792

    class FakePage:
        rect = FakeRect()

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


def test_docx_rejects_oversized_xml_before_decompression(monkeypatch):
    class FakeInfo:
        filename = "word/document.xml"
        file_size = 21 * 1024 * 1024

    class FakeArchive:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def infolist(self):
            return [FakeInfo()]

    monkeypatch.setattr(document_extraction.zipfile, "ZipFile", FakeArchive)
    result = document_extraction.ExtractionResult(
        filename="large.docx", suffix=".docx", text=""
    )

    try:
        document_extraction._extract_docx(b"PK\\x03\\x04", result)
    except document_extraction.ExtractionError as exc:
        assert "الحد الآمن" in str(exc)
    else:
        raise AssertionError("oversized DOCX XML should be rejected")


def test_image_rejects_extreme_dimensions_before_ocr(monkeypatch):
    from PIL import Image

    class FakeImage:
        size = (10_000, 10_000)
        mode = "RGB"

        def close(self):
            self.closed = True

    fake = FakeImage()
    monkeypatch.setattr(Image, "open", lambda *args, **kwargs: fake)
    monkeypatch.setattr(document_extraction, "_ocr_available", lambda: True)
    result = document_extraction.ExtractionResult(
        filename="large.png", suffix=".png", text=""
    )

    try:
        document_extraction._extract_image(b"image", result)
    except document_extraction.ExtractionError as exc:
        assert "40 مليون بكسل" in str(exc)
    else:
        raise AssertionError("oversized image should be rejected")
    assert fake.closed is True



def test_pdf_rejects_excessive_page_count(monkeypatch):
    class FakeDocument:
        page_count = 301

        def close(self):
            self.closed = True

    fake = FakeDocument()
    monkeypatch.setattr(pymupdf, "open", lambda **kwargs: fake)
    result = document_extraction.ExtractionResult(
        filename="large.pdf", suffix=".pdf", text=""
    )

    try:
        document_extraction._extract_pdf(b"%PDF-fake", result)
    except document_extraction.ExtractionError as exc:
        assert "300 صفحة" in str(exc)
    else:
        raise AssertionError("oversized PDF should be rejected")
    assert fake.closed is True


def test_pdf_ocr_rejects_extreme_page_dimensions(monkeypatch):
    class FakeRect:
        width = 20_000
        height = 20_000

    class FakePage:
        rect = FakeRect()

        def get_pixmap(self, **kwargs):
            raise AssertionError("must reject before raster allocation")

    errors = []
    assert document_extraction._ocr_pdf_page(FakePage(), pymupdf, errors) == ""
    assert any("أبعاد صفحة PDF" in item for item in errors)
