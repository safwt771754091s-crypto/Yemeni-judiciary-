"""Tests for rendering bounded PDF pages into R2-ready image artifacts."""
from __future__ import annotations

import pytest

pymupdf = pytest.importorskip("pymupdf")

from app.services.document_extraction import (\n    ExtractionError,\n    ocr_page_image_bytes,\n    render_pdf_pages_for_queue,\n)


def _pdf_bytes(page_count: int = 1) -> bytes:
    document = pymupdf.open()
    for index in range(page_count):
        page = document.new_page()
        page.insert_text((72, 72), f"Yemeni judiciary test page {index + 1}")
    payload = document.tobytes()
    document.close()
    return payload


def test_render_pdf_pages_returns_one_png_per_page():
    pages = render_pdf_pages_for_queue(_pdf_bytes(2), dpi=96)
    assert len(pages) == 2
    assert all(page.startswith(b"\x89PNG\r\n\x1a\n") for page in pages)


def test_render_pdf_pages_rejects_page_limit_before_queueing():
    with pytest.raises(ExtractionError, match="لا يتجاوز"):
        render_pdf_pages_for_queue(_pdf_bytes(2), dpi=96, max_pages=1)


def test_render_pdf_pages_rejects_non_pdf_payload():
    with pytest.raises(ExtractionError, match="ليس PDF"):
        render_pdf_pages_for_queue(b"not a pdf")



def test_ocr_page_image_bytes_uses_local_tesseract(monkeypatch):
    from io import BytesIO

    from PIL import Image
    import pytesseract

    output = BytesIO()
    Image.new("RGB", (80, 40), "white").save(output, format="PNG")
    monkeypatch.setattr("app.services.document_extraction._tesseract_available", lambda: True)
    monkeypatch.setattr(pytesseract, "image_to_string", lambda *args, **kwargs: "محكمة مارب الابتدائية")
    assert ocr_page_image_bytes(output.getvalue()) == "محكمة مارب الابتدائية"


def test_ocr_page_image_bytes_fails_closed_without_tesseract(monkeypatch):
    from io import BytesIO

    from PIL import Image

    output = BytesIO()
    Image.new("RGB", (80, 40), "white").save(output, format="PNG")
    monkeypatch.setattr("app.services.document_extraction._tesseract_available", lambda: False)
    with pytest.raises(ExtractionError, match="Tesseract"):
        ocr_page_image_bytes(output.getvalue())
