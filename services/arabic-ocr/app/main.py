"""Stateless, private Arabic OCR worker for Yemeni Judiciary.

The worker processes one raster image in memory and returns plain text only.
It never persists the uploaded image or extracted court-document text.
"""
from __future__ import annotations

import io
import os
import secrets

import pytesseract
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

SERVICE_TOKEN = os.environ.get("OCR_SERVICE_TOKEN", "").strip()
MAX_UPLOAD_BYTES = int(os.environ.get("OCR_MAX_UPLOAD_BYTES", str(12 * 1024 * 1024)))
MAX_PIXELS = 40_000_000
OCR_LANGUAGES = os.environ.get("OCR_LANGUAGES", "ara+eng")
OCR_TIMEOUT_SECONDS = int(os.environ.get("OCR_TIMEOUT_SECONDS", "45"))

Image.MAX_IMAGE_PIXELS = MAX_PIXELS

app = FastAPI(
    title="Yemeni Judiciary Arabic OCR",
    version="1.0.0",
    description="Private, stateless Arabic/English OCR. No document persistence.",
)


def _authorized(authorization: str | None) -> bool:
    if not SERVICE_TOKEN or not authorization:
        return False
    scheme, _, supplied = authorization.partition(" ")
    return scheme.lower() == "bearer" and secrets.compare_digest(supplied, SERVICE_TOKEN)


@app.get("/health")
async def health() -> dict[str, object]:
    try:
        version = str(pytesseract.get_tesseract_version())
        languages = set(pytesseract.get_languages(config=""))
        required = set(OCR_LANGUAGES.split("+"))
        ready = required.issubset(languages)
        return {
            "ok": ready and bool(SERVICE_TOKEN),
            "service": "private-ocr",
            "engine": "tesseract",
            "version": version,
            "languages": sorted(languages),
            "model_available": ready,
            "auth_configured": bool(SERVICE_TOKEN),
        }
    except Exception:
        return {
            "ok": False,
            "service": "private-ocr",
            "engine": "tesseract",
            "model_available": False,
            "auth_configured": bool(SERVICE_TOKEN),
        }


@app.post("/v1/ocr")
async def recognize(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    if not _authorized(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="Empty image")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds size limit")
    try:
        with Image.open(io.BytesIO(content)) as source:
            source.verify()
        with Image.open(io.BytesIO(content)) as source:
            if source.width < 1 or source.height < 1 or source.width * source.height > MAX_PIXELS:
                raise HTTPException(status_code=413, detail="Image dimensions exceed limit")
            image = source.convert("L")
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(status_code=415, detail="Unsupported or invalid image") from None

    try:
        text = await run_in_threadpool(
            pytesseract.image_to_string,
            image,
            lang=OCR_LANGUAGES,
            config="--oem 1 --psm 6",
            timeout=OCR_TIMEOUT_SECONDS,
        )
    except RuntimeError:
        raise HTTPException(status_code=504, detail="OCR processing timed out") from None
    finally:
        image.close()
    return {"text": text or ""}
