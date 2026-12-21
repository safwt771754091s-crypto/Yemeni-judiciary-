"""Private local Arabic OCR worker.

Nuqta's quantized 0.8B vision model runs in the local Ollama service. Tesseract
is a local emergency fallback. Uploaded images are never persisted.
"""
from __future__ import annotations

import base64
import hmac
import io
import json
import os
import urllib.error
import urllib.request

import pytesseract
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

TOKEN = os.environ.get("OCR_SERVICE_TOKEN", "")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")
NUQTA_MODEL = os.environ.get(
    "NUQTA_MODEL",
    "hf.co/SalahALHaismawi/Nuqta-Arabic-OCR-0.8B-GGUF:Q4_K_M",
)
MAX_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000
OLLAMA_TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "300"))

app = FastAPI(title="Yemeni Judiciary Local Arabic OCR", docs_url=None, redoc_url=None)


def _authorized(value: str | None) -> bool:
    if not TOKEN or not value:
        return False
    expected = f"Bearer {TOKEN}"
    return hmac.compare_digest(value.encode("utf-8"), expected.encode("utf-8"))


def _tesseract_ready() -> bool:
    try:
        return {"ara", "eng"}.issubset(set(pytesseract.get_languages(config="")))
    except Exception:
        return False


def _ollama_ready() -> bool:
    try:
        request = urllib.request.Request(f"{OLLAMA_URL}/api/tags", method="GET")
        with urllib.request.urlopen(request, timeout=3):
            return True
    except Exception:
        return False


def _ollama_model_ready() -> bool:
    try:
        request = urllib.request.Request(f"{OLLAMA_URL}/api/tags", method="GET")
        with urllib.request.urlopen(request, timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
        models = payload.get("models", []) if isinstance(payload, dict) else []
        return any(
            isinstance(item, dict) and item.get("name") == NUQTA_MODEL
            for item in models
        )
    except Exception:
        return False


@app.get("/health")
def health() -> dict[str, object]:
    model_ready = _ollama_model_ready()
    tesseract_ready = _tesseract_ready()
    ollama_ready = _ollama_ready()
    return {
        "ok": bool(TOKEN and (model_ready or tesseract_ready)),
        "service": "local-arabic-ocr",
        "engine": "nuqta-ollama" if model_ready else (
            "tesseract-fallback" if tesseract_ready else None
        ),
        "primary_engine": "nuqta-ollama",
        "model": NUQTA_MODEL,
        "model_available": model_ready,
        "ollama_available": ollama_ready,
        "tesseract_fallback_available": tesseract_ready,
        "authentication_configured": bool(TOKEN),
    }


def _nuqta_transcribe(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=94, optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    payload = {
        "model": NUQTA_MODEL,
        "prompt": (
            "Transcribe the Arabic text in this legal document image exactly as printed. "
            "Preserve names, numbers, dates, article references, line order and punctuation. "
            "Do not summarize, infer, translate, or add words. Mark genuinely unreadable "
            "segments as [غير مقروء]. Return only the transcription."
        ),
        "images": [encoded],
        "stream": False,
        "think": False,
        "keep_alive": "24h",
        "options": {"temperature": 0},
    }
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/generate",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=OLLAMA_TIMEOUT) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read(500).decode("utf-8", errors="replace")
        raise RuntimeError(f"Ollama OCR HTTP {exc.code}: {detail}") from None
    text = result.get("response") if isinstance(result, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError("Nuqta returned no transcription")
    return text.strip()


def _recognize(raw: bytes) -> dict[str, str]:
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
        try:
            text = _nuqta_transcribe(image)
            return {"text": text, "engine": f"nuqta:{NUQTA_MODEL}"}
        except Exception as exc:
            errors.append(f"Nuqta/Ollama failed: {type(exc).__name__}")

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

    raise HTTPException(
        status_code=503,
        detail="; ".join(errors) if errors else "No local OCR engine is ready",
    )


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
    return await run_in_threadpool(_recognize, raw)
