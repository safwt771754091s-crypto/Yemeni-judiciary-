"""Tests for rendering bounded PDF pages into R2-ready image artifacts."""
from __future__ import annotations

import pytest

pymupdf = pytest.importorskip("pymupdf")

from app.services.document_extraction import ExtractionError, render_pdf_pages_for_queue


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
