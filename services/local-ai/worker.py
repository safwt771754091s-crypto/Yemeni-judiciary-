"""Private local Arabic OCR worker with Nuqta primary and Tesseract fallback."""
from __future__ import annotations

import hmac
import io
import os
import tempfile
import threading

import pytesseract
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError

TOKEN = os.environ.get("OCR_SERVICE_TOKEN", "")
NUQTA_ENABLED = os.environ.get("NUQTA_ENABLED", "true").lower() in {"1", "true", "yes"}
NUQTA_MODEL = os.environ.get("NUQTA_MODEL", "nuqta-0.8b")
MAX_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000

_nuqta = None
_nuqta_error: str | None = None
_nuqta_lock = threading.Lock()
app = FastAPI(title="Yemeni Judiciary Local Arabic OCR", docs_url=None, redoc_url=None)


def _load_nuqta():
    """Load the local model once; model weights are cached in the mounted volume."""
    global _nuqta, _nuqta_error
    if not NUQTA_ENABLED or _nuqta_error is not None:
        return _nuqta
    if _nuqta is not None:
        return _nuqta
    with _nuqta_lock:
        if _nuqta is not None or _nuqta_error is not None:
            return _nuqta
        try:
            from nuqta import OCR
            _nuqta = OCR(NUQTA_MODEL)
        except Exception as exc:
            _nuqta_error = type(exc).__name__
    return _nuqta


def _tesseract_ready() -> bool:
    try:
        return {"ara", "eng"}.issubset(set(pytesseract.get_languages(config="")))
    except Exception:
        return False


def _authorized(value: str | None) -> bool:
    if not TOKEN or not value:
        return False
    expected = f"Bearer {TOKEN}"
    return hmac.compare_digest(value.encode("utf-8"), expected.encode("utf-8"))


@app.get("/health")
def health() -> dict[str, object]:
    tesseract = _tesseract_ready()
    return {
        "ok": bool(TOKEN and (tesseract or _nuqta is not None)),
        "service": "local-arabic-ocr",
        "nuqta": {
            "enabled": NUQTA_ENABLED,
            "model": NUQTA_MODEL if NUQTA_ENABLED else None,
            "state": "loaded" if _nuqta is not None else ("unavailable" if _nuqta_error else "not_loaded"),
            "error": _nuqta_error,
        },
        "tesseract": {"available": tesseract, "languages": ["ara", "eng"] if tesseract else []},
        "authentication_configured": bool(TOKEN),
    }


@app.post("/v1/ocr")
async def recognize(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    if not _authorized(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    raw = await file.read(MAX_BYTES + 1)
    if not raw or len(raw) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Image is empty or exceeds 15 MiB")

    try:
        with Image.open(io.BytesIO(raw)) as source:
            if source.width <= 0 or source.height <= 0 or source.width * source.height > MAX_PIXELS:
                raise HTTPException(status_code=413, detail="Image dimensions exceed safe limit")
            source.verify()
    except UnidentifiedImageError:
        raise HTTPException(status_code=415, detail="Unsupported image format") from None

    with Image.open(io.BytesIO(raw)) as source:
        image = source.convert("RGB")
        image.load()

    errors: list[str] = []
    try:
        model = _load_nuqta()
        if model is not None:
            with tempfile.NamedTemporaryFile(suffix=".png") as temp:
                image.save(temp.name, format="PNG")
                try:
                    result = model.read(temp.name)
                    text = getattr(result, "text", "") or ""
                    if text.strip():
                        return {"text": text, "engine": f"nuqta:{NUQTA_MODEL}"}
                    errors.append("Nuqta returned empty text")
                except Exception as exc:
                    errors.append(f"Nuqta failed: {type(exc).__name__}")

        if _tesseract_ready():
            try:
                text = pytesseract.image_to_string(image, lang="ara+eng", config="--psm 6")
                if text.strip():
                    return {"text": text, "engine": "tesseract-ara-eng"}
                errors.append("Tesseract returned empty text")
            except Exception as exc:
                errors.append(f"Tesseract failed: {type(exc).__name__}")
    finally:
        image.close()

    detail = "; ".join(errors) if errors else "No local OCR engine is ready"
    raise HTTPException(status_code=503, detail=detail)
