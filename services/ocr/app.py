"""Private, stateless Arabic OCR worker. No document or text persistence."""
from __future__ import annotations

import hmac
import io
import os

import pytesseract
from starlette.concurrency import run_in_threadpool

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError

app = FastAPI(title="Judiciary Arabic OCR", docs_url=None, redoc_url=None)
TOKEN = os.environ.get("OCR_SERVICE_TOKEN", "")
MAX_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000


@app.get("/health")
def health() -> dict[str, object]:
    try:
        version = str(pytesseract.get_tesseract_version())
        languages = set(pytesseract.get_languages(config=""))
    except Exception:
        raise HTTPException(status_code=503, detail="OCR engine unavailable") from None
    if not {"ara", "eng"}.issubset(languages):
        raise HTTPException(status_code=503, detail="Arabic/English language data missing")
    return {"ok": True, "engine": "tesseract", "version": version, "languages": ["ara", "eng"]}


@app.post("/v1/ocr")
async def recognize(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    if not TOKEN:
        raise HTTPException(status_code=503, detail="OCR service is not configured")
    supplied = authorization or ""
    expected = f"Bearer {TOKEN}"
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")
    raw = await file.read(MAX_BYTES + 1)
    if not raw or len(raw) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Image is empty or exceeds 15 MiB")
    try:
        with Image.open(io.BytesIO(raw)) as source:
            if source.width <= 0 or source.height <= 0 or source.width * source.height > MAX_PIXELS:
                raise HTTPException(status_code=413, detail="Image dimensions exceed safe limit")
            image = source.convert("RGB")
            image.load()
    except UnidentifiedImageError:
        raise HTTPException(status_code=415, detail="Unsupported image format") from None
    try:
        # Tesseract is a blocking native process; do not stall the OCR service's
        # event loop while a court page is being recognized.
        text = await run_in_threadpool(
            pytesseract.image_to_string, image, lang="ara+eng", config="--psm 6"
        )
    except Exception:
        raise HTTPException(status_code=503, detail="OCR processing failed") from None
    finally:
        image.close()
    return {"text": text}
