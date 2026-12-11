"""Extraction tests: the text layer, the OCR fallback and the readiness report.

The dangerous failure here is silent. A PDF whose embedded font has no Unicode
map extracts as a long run of separators; a length test accepts it, the page is
never OCR'd, and the judge is handed a case with no facts. These tests pin the
gate that decides whether a page's text layer is worth keeping.
"""
from __future__ import annotations

import io

import pytest

from app.services.document_extraction import ocr_status, usable_text

ARABIC_FILING = """الجمهورية اليمنية
المحكمة الابتدائية التجارية بأمانة العاصمة
الدعوى رقم 001/2026
المدعي: شركة النور لتجارة مواد البناء
"""


class TestUsableText:
    def test_separator_runs_are_not_text(self):
        """A dead text layer is long and worthless at the same time."""
        garbage = "········· ······· ·········· ········ " * 5
        assert len(garbage) > 80
        assert usable_text(garbage) is False

    def test_replacement_characters_are_not_text(self):
        assert usable_text("\ufffd" * 200) is False

    def test_empty_and_whitespace_are_not_text(self):
        assert usable_text("") is False
        assert usable_text("    \n\t  ") is False

    def test_real_arabic_text_is_text(self):
        assert usable_text(ARABIC_FILING) is True

    def test_a_few_stray_characters_are_not_enough(self):
        assert usable_text("أ ب ج") is False


class TestOcrReadiness:
    def test_readiness_reports_ocr(self):
        """A missing engine must be visible before a scanned case is filed."""
        status = ocr_status()
        assert set(status) >= {"enabled", "available", "languages"}
        if status["enabled"] and status["available"]:
            assert isinstance(status["languages"], list)

    def test_readiness_endpoint_surfaces_ocr(self):
        from fastapi.testclient import TestClient

        from app.main import app

        response = TestClient(app).get("/api/v1/health/ready")
        assert response.status_code == 200
        assert "ocr" in response.json()


class TestPdfOcrFallback:
    """A page whose text layer is unusable must be re-read from its pixels."""

    @staticmethod
    def _pdf(text_layer: str, with_scan: bool) -> bytes:
        pymupdf = pytest.importorskip("pymupdf")
        from PIL import Image, ImageDraw, ImageFont

        doc = pymupdf.open()
        page = doc.new_page(width=1400, height=700)
        if text_layer:
            page.insert_text((70, 90), text_layer, fontname="helv", fontsize=11)
        if with_scan:
            font = ImageFont.truetype(
                "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf", 34
            )
            lines = ARABIC_FILING.splitlines()
            image = Image.new("RGB", (1400, 90 + len(lines) * 58), "white")
            draw = ImageDraw.Draw(image)
            y = 45
            for line in lines:
                draw.text((70, y), line, fill="black", font=font, direction="rtl")
                y += 58
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            page.insert_image(page.rect, stream=buffer.getvalue())
        data = doc.tobytes()
        doc.close()
        return data

    def test_dead_text_layer_falls_back_to_ocr(self):
        from app.services.document_extraction import extract_from_bytes

        status = ocr_status()
        assert status["enabled"] and status["available"], (
            "Tesseract is required for this test: install it with "
            "`apt-get install tesseract-ocr tesseract-ocr-ara`. Skipping here would "
            "let the OCR path regress unnoticed, which is the failure these tests exist "
            "to catch."
        )

        garbage = "········· ······· ·········· ········ " * 5
        result = extract_from_bytes("broken-layer.pdf", self._pdf(garbage, with_scan=True))
        page = result.pages[0]
        assert page.method == "ocr", "a worthless text layer must not be trusted"
        assert "المحكمة" in page.text

    def test_typed_page_keeps_its_text_layer(self):
        from app.services.document_extraction import extract_from_bytes

        result = extract_from_bytes(
            "typed.pdf", self._pdf("Civil Case No. 001/2026 filed at the registry.", False)
        )
        assert result.pages[0].method == "text"

    def test_true_scan_with_no_text_layer_is_read(self):
        """The case the whole OCR path exists for: pixels only, no text at all."""
        from app.services.document_extraction import extract_from_bytes

        status = ocr_status()
        assert status["enabled"] and status["available"], (
            "Tesseract is required for this test: install it with "
            "`apt-get install tesseract-ocr tesseract-ocr-ara`. Skipping here would "
            "let the OCR path regress unnoticed, which is the failure these tests exist "
            "to catch."
        )

        data = self._pdf("", with_scan=True)
        with pytest.importorskip("pymupdf").open(stream=data, filetype="pdf") as doc:
            assert doc[0].get_text("text").strip() == "", "fixture must carry no text"

        result = extract_from_bytes("scan.pdf", data)
        page = result.pages[0]
        assert page.method == "ocr"
        assert result.used_ocr is True
        assert "المحكمة" in page.text
        assert "شركة النور" in page.text

    def test_page_nothing_can_read_is_reported_not_passed_as_text(self):
        """OCR finding nothing must not leave the garbage layer looking like text.

        A page of dots is unreadable. Keeping the layer hands the pipeline 188
        characters it believes are the case, and the clerk is never told the
        page was not read.
        """
        from app.services.document_extraction import extract_from_bytes

        status = ocr_status()
        assert status["enabled"] and status["available"], (
            "Tesseract is required for this test: install it with "
            "`apt-get install tesseract-ocr tesseract-ocr-ara`. Skipping here would "
            "let the OCR path regress unnoticed, which is the failure these tests exist "
            "to catch."
        )

        garbage = "." * 300
        result = extract_from_bytes("dots.pdf", self._pdf(garbage, with_scan=False))
        page = result.pages[0]
        assert page.method == "unreadable"
        assert page.text == ""
        assert any("تعذّرت قراءة الصفحات" in w for w in result.warnings)


def test_remote_ocr_uses_backend_key_and_checks_tenant(monkeypatch):
    from app.services import document_extraction as extraction

    monkeypatch.setattr(extraction.settings, "ocr_service_url", "https://ocr.example")
    monkeypatch.setattr(extraction.settings, "ocr_service_api_key", "test-secret")
    monkeypatch.setattr(extraction.settings, "ocr_service_tenant_id", "judiciary")
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "tenant_id": "judiciary",
                "status": "done",
                "pages": [
                    {"text": ARABIC_FILING, "mean_confidence": 0.94},
                    {"text": "ملحق القضية", "mean_confidence": 0.91},
                ],
                "warnings": [],
            }

    def fake_post(url, *, headers, data, files, timeout):
        captured.update(url=url, headers=headers, data=data, files=files, timeout=timeout)
        return FakeResponse()

    import httpx
    monkeypatch.setattr(httpx, "post", fake_post)

    text, warnings = extraction._remote_ocr_bytes("scan.png", b"image-bytes", "image/png")

    assert "المحكمة الابتدائية" in text
    assert "ملحق القضية" in text
    assert "\n\n" in text
    assert r"\n\n" not in text
    assert captured["headers"] == {"x-api-key": "test-secret"}
    assert captured["url"] == "https://ocr.example/api/v1/ocr/parse"
    assert any(
        "قبل المراجعة البشرية" in warning and "مطابقته بالأصل" in warning
        for warning in warnings
    )


def test_remote_ocr_rejects_unexpected_tenant(monkeypatch):
    from app.services import document_extraction as extraction

    monkeypatch.setattr(extraction.settings, "ocr_service_url", "https://ocr.example")
    monkeypatch.setattr(extraction.settings, "ocr_service_api_key", "test-secret")
    monkeypatch.setattr(extraction.settings, "ocr_service_tenant_id", "judiciary")

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "tenant_id": "another-court",
                "status": "done",
                "pages": [{"text": ARABIC_FILING, "mean_confidence": 0.99}],
                "warnings": [],
            }

    import httpx
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: FakeResponse())

    text, warnings = extraction._remote_ocr_bytes("scan.png", b"image-bytes", "image/png")

    assert text == ""
    assert any("هوية خدمة OCR" in warning for warning in warnings)


def test_remote_ocr_low_confidence_is_flagged_for_human_review(monkeypatch):
    from app.services import document_extraction as extraction

    monkeypatch.setattr(extraction.settings, "ocr_service_url", "https://ocr.example")
    monkeypatch.setattr(extraction.settings, "ocr_service_api_key", "test-secret")
    monkeypatch.setattr(extraction.settings, "ocr_service_tenant_id", "judiciary")
    monkeypatch.setattr(extraction.settings, "ocr_service_min_confidence", 0.60)

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "tenant_id": "judiciary",
                "status": "done",
                "pages": [{"text": ARABIC_FILING, "mean_confidence": 0.25}],
                "warnings": [],
            }

    import httpx
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: FakeResponse())

    text, warnings = extraction._remote_ocr_bytes("scan.png", b"image-bytes", "image/png")

    assert text
    assert any("ثقة OCR منخفضة" in warning for warning in warnings)

def test_remote_ocr_counts_as_available_without_local_tesseract(monkeypatch):
    from app.services import document_extraction as extraction

    monkeypatch.setattr(extraction.settings, "ocr_enabled", True)
    monkeypatch.setattr(extraction.settings, "ocr_service_url", "https://ocr.example")
    monkeypatch.setattr(extraction.settings, "ocr_service_api_key", "x" * 40)
    monkeypatch.setattr(extraction, "_tesseract_available", lambda: False)

    status = extraction.ocr_status()

    assert status["enabled"] is True
    assert status["available"] is True
    assert status["local_available"] is False
    assert status["remote_configured"] is True
    assert status["provider"] == "remote"
    assert status["error"] is None

