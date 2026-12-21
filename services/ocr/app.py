"""Private, stateless Arabic OCR worker. No document or text persistence."""
from __future__ import annotations

import hmac
import io
import os

import pytesseract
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
        text = pytesseract.image_to_string(image, lang="ara+eng", config="--psm 6")
    except Exception:
        raise HTTPException(status_code=503, detail="OCR processing failed") from None
    finally:
        image.close()
    return {"text": text}


@app.post("/v1/ocr/pdf-page")
async def recognize_pdf_page(
    file: UploadFile = File(...),
    page_index: int = 0,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    """OCR exactly one PDF page so queue consumers can checkpoint each page."""
    if not TOKEN:
        raise HTTPException(status_code=503, detail="OCR service is not configured")
    supplied = authorization or ""
    expected = f"Bearer {TOKEN}"
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")
    if page_index < 0 or page_index >= 100:
        raise HTTPException(status_code=422, detail="Page index is outside the supported range")
    raw = await file.read(25 * 1024 * 1024 + 1)
    if not raw or len(raw) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="PDF is empty or exceeds 25 MiB")
    if not raw.startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="Expected a PDF document")
    try:
        import fitz
        with fitz.open(stream=raw, filetype="pdf") as document:
            if document.page_count < 1 or document.page_count > 100:
                raise HTTPException(status_code=413, detail="PDF page count exceeds 100")
            if page_index >= document.page_count:
                raise HTTPException(status_code=422, detail="Page index exceeds document length")
            page = document.load_page(page_index)
            scale = 220 / 72
            rect = page.rect
            if rect.width <= 0 or rect.height <= 0 or rect.width * rect.height * scale * scale > MAX_PIXELS:
                raise HTTPException(status_code=413, detail="PDF page dimensions exceed safe limit")
            pix = page.get_pixmap(dpi=220, colorspace=fitz.csGRAY, alpha=False)
            image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            try:
                text = pytesseract.image_to_string(image, lang="ara+eng", config="--psm 6")
            finally:
                image.close()
            return {"text": text, "page_index": page_index, "page_count": document.page_count}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="PDF page could not be rendered or OCR'd") from None

@app.post("/v1/pdf/info")
async def inspect_pdf(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
) -> dict[str, int]:
    """Return bounded PDF metadata so the API can enqueue one task per page."""
    if not TOKEN:
        raise HTTPException(status_code=503, detail="OCR service is not configured")
    supplied = authorization or ""
    expected = f"Bearer {TOKEN}"
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")
    raw = await file.read(25 * 1024 * 1024 + 1)
    if not raw or len(raw) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="PDF is empty or exceeds 25 MiB")
    if not raw.startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="Expected a PDF document")
    try:
        import fitz
        with fitz.open(stream=raw, filetype="pdf") as document:
            page_count = document.page_count
            if page_count < 1 or page_count > 100:
                raise HTTPException(status_code=413, detail="PDF page count exceeds 100")
            return {"page_count": page_count, "file_size": len(raw)}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="PDF metadata could not be read") from None
