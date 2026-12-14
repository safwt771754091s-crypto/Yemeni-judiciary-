"""The intake refusal must name the real cause.

When a scan cannot be read, two very different things may have happened: the
file has no text and OCR could not recover any, or the server has no OCR engine
at all. The first is the clerk's problem and a better scan fixes it. The second
is the deployment's problem and no re-scan will ever fix it. Telling the clerk to
"enable OCR" when OCR is enabled and the binary is simply absent sends them to
redo work that cannot succeed, which is what the live site did while running on
a serverless runtime without Tesseract.
"""

from __future__ import annotations

import io

import pytest

from app.api.v1.routes import intake as intake_route
from app.main import app
from app.services import document_extraction


@pytest.fixture
async def client():
    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _auth_headers(client) -> dict[str, str]:
    from app.services.auth import auth_service

    await auth_service.ensure_owner()
    response = await client.post(
        "/api/v1/auth/login", json={"username": "owner", "password": "Owner@Yemen2026"}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _scanned_pdf() -> bytes:
    """A page that is a picture only: no text layer, so extraction needs OCR."""
    pymupdf = pytest.importorskip("pymupdf")
    from PIL import Image

    image = Image.new("RGB", (900, 300), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")

    doc = pymupdf.open()
    page = doc.new_page(width=900, height=300)
    page.insert_image(page.rect, stream=buffer.getvalue())
    data = doc.tobytes()
    doc.close()
    return data


async def test_missing_engine_is_reported_as_a_deployment_problem(client, monkeypatch):
    """With OCR enabled but absent, the message must not blame the scan."""
    monkeypatch.setattr(
        intake_route,
        "ocr_status",
        lambda: {"enabled": True, "available": False, "languages": []},
    )
    response = await client.post(
        "/api/v1/cases/intake",
        headers=await _auth_headers(client),
        files={"files": ("scan.pdf", _scanned_pdf(), "application/pdf")},
        data={"generate_judgment": "false"},
    )
    assert response.status_code == 422, response.text
    message = response.json()["error"]["message"]
    assert "الخادم" in message
    assert "حقل text" in message
    # It must not tell the clerk to enable something that is already enabled.
    assert "تأكد من تفعيل" not in message


async def test_unreadable_scan_blames_the_scan(client, monkeypatch):
    """With the engine present but nothing recovered, the scan is the problem."""
    monkeypatch.setattr(
        intake_route,
        "ocr_status",
        lambda: {"enabled": True, "available": True, "languages": ["ara"]},
    )
    monkeypatch.setattr(document_extraction, "_ocr_image", lambda image: "")
    response = await client.post(
        "/api/v1/cases/intake",
        headers=await _auth_headers(client),
        files={"files": ("scan.pdf", _scanned_pdf(), "application/pdf")},
        data={"generate_judgment": "false"},
    )
    assert response.status_code == 422, response.text
    message = response.json()["error"]["message"]
    assert "إعادة تصويرها" in message


async def test_provider_failure_details_are_returned_to_the_clerk(client, monkeypatch):
    """A configured provider that times out/returns 503 is not a bad scan."""
    monkeypatch.setattr(
        intake_route,
        "ocr_status",
        lambda: {"enabled": True, "available": True, "languages": ["ara"]},
    )

    def fail_provider(image):
        raise RuntimeError("Gemini Vision OCR returned HTTP 503: temporary overload")

    monkeypatch.setattr(document_extraction, "_ocr_image", fail_provider)
    response = await client.post(
        "/api/v1/cases/intake",
        headers=await _auth_headers(client),
        files={"files": ("scan.pdf", _scanned_pdf(), "application/pdf")},
        data={"generate_judgment": "false"},
    )
    assert response.status_code == 422, response.text
    message = response.json()["error"]["message"]
    assert "HTTP 503" in message
    assert "Gemini Vision OCR" in message


async def test_disabled_ocr_is_not_blamed_on_the_scan(client, monkeypatch):
    """With OCR switched off, the message must not claim OCR was tried."""
    monkeypatch.setattr(intake_route.settings, "ocr_enabled", False)
    response = await client.post(
        "/api/v1/cases/intake",
        headers=await _auth_headers(client),
        files={"files": ("scan.pdf", _scanned_pdf(), "application/pdf")},
        data={"generate_judgment": "false"},
    )
    assert response.status_code == 422, response.text
    message = response.json()["error"]["message"]
    assert "معطّل" in message
    assert "إعادة تصويرها" not in message
