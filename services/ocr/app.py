"""Private, stateless OCR worker using the vendored local Arabic pipeline."""
from __future__ import annotations

import asyncio
import hmac
import os

from fastapi import FastAPI, File, Header, HTTPException, UploadFile

from ocr_engine.core.config import get_settings
from ocr_engine.schemas.ocr import ProcessingOptions
from ocr_engine.vision import engine, pipeline
from ocr_engine.vision.validation import UploadRejected, validate_upload

app = FastAPI(title="Judiciary Local Arabic OCR", docs_url=None, redoc_url=None)
TOKEN = os.environ.get("OCR_SERVICE_TOKEN", "")
MAX_BYTES = 15 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = get_settings().request_timeout_seconds


@app.get("/health")
def health() -> dict[str, object]:
    info = engine.engine_info()
    if not info.available or not {"ara", "eng"}.issubset(set(info.languages)):
        raise HTTPException(status_code=503, detail=info.error or "Arabic/English OCR data missing")
    return {
        "ok": True,
        "engine": "tesseract-local-arabic-pipeline",
        "version": info.version,
        "languages": [language for language in ("ara", "eng") if language in info.languages],
        "offline_inference": True,
        "pipeline": "preprocess-layout-confidence-v1",
    }


@app.post("/v1/ocr")
async def recognize(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    if not TOKEN:
        raise HTTPException(status_code=503, detail="OCR service is not configured")
    supplied = authorization or ""
    expected = f"Bearer {TOKEN}"
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")

    raw = await file.read(MAX_BYTES + 1)
    if not raw or len(raw) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="File is empty or exceeds 15 MiB")

    try:
        upload = validate_upload(raw, file.filename)
    except UploadRejected as exc:
        raise HTTPException(status_code=422, detail=exc.message) from None

    try:
        languages = engine.normalise_languages("ara+eng")
        options = ProcessingOptions(
            detect_orientation=True,
            deskew=True,
            denoise=False,
            threshold=False,
            tables=False,
            psm=6,
            dpi=300,
        )
        pages, warnings, elapsed_ms = await asyncio.wait_for(
            asyncio.to_thread(
                pipeline.process_with_timing, upload, languages, options
            ),
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="Local OCR processing timed out") from None
    except Exception as exc:
        # Keep document content and internal paths out of client errors and logs.
        raise HTTPException(
            status_code=503,
            detail=f"Local OCR processing failed ({exc.__class__.__name__})",
        ) from None

    text = "\n\n".join(page.text for page in pages if page.text.strip())
    readable = sum(1 for page in pages if page.text.strip())
    return {
        "text": text,
        "status": "done" if readable == len(pages) and readable else (
            "partial" if readable else "unreadable"
        ),
        "page_count": len(pages),
        "readable_pages": readable,
        "processing_ms": elapsed_ms,
        "engine": "tesseract-local-arabic-pipeline",
        "warnings": warnings + [warning for page in pages for warning in page.warnings],
    }
