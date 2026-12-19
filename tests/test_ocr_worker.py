"""The standalone OCR service must not block its ASGI event loop during Tesseract."""
from __future__ import annotations

import asyncio
import io

from fastapi.testclient import TestClient
from PIL import Image

from services.ocr import app as ocr_worker


def test_tesseract_runs_in_threadpool(monkeypatch):
    monkeypatch.setattr(ocr_worker, "TOKEN", "test-ocr-token")
    called = False

    async def tracked_threadpool(func, *args, **kwargs):
        nonlocal called
        called = True
        return await asyncio.to_thread(func, *args, **kwargs)

    monkeypatch.setattr(ocr_worker, "run_in_threadpool", tracked_threadpool)
    monkeypatch.setattr(
        ocr_worker.pytesseract,
        "image_to_string",
        lambda image, **kwargs: "نص عربي تجريبي",
    )

    image_buffer = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(image_buffer, format="PNG")

    client = TestClient(ocr_worker.app)
    response = client.post(
        "/v1/ocr",
        files={"file": ("page.png", image_buffer.getvalue(), "image/png")},
        headers={"Authorization": "Bearer test-ocr-token"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["text"] == "نص عربي تجريبي"
    assert called
