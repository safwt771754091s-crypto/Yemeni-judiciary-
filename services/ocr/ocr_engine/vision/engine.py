"""Tesseract access, with the language files checked rather than assumed.

Configuring ``lang="ara"`` means nothing if ``ara.traineddata`` is absent: the
call fails at request time with an engine error that looks like a bad document.
Readiness checks the file on disk, and a request naming an unavailable language
is refused before any work is done.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from ocr_engine.core.config import get_settings


class OcrEngineError(Exception):
    pass


class LanguageUnavailable(OcrEngineError):
    def __init__(self, missing: list[str], available: list[str]) -> None:
        super().__init__(f"language(s) not installed: {', '.join(missing)}")
        self.missing = missing
        self.available = available


@dataclass(frozen=True)
class EngineInfo:
    available: bool
    version: str = ""
    languages: list[str] = field(default_factory=list)
    tessdata_dir: str = ""
    error: str = ""
    notes: list[str] = field(default_factory=list)


def _tessdata_dir() -> Path:
    settings = get_settings()
    if settings.tessdata_prefix:
        return Path(settings.tessdata_prefix)
    binary = _binary()
    if binary:
        candidate = Path(binary).resolve().parent / "tessdata"
        if candidate.is_dir():
            return candidate
    return Path("/usr/share/tesseract-ocr/5/tessdata")


def _binary() -> str:
    """Resolve the tesseract executable.

    A configured path that does not exist is a configuration mistake, not a
    reason to refuse every request: a `.env` carried over from a Windows
    machine would otherwise take the service down on Linux. The fallback is
    recorded in EngineInfo.notes so readiness shows it instead of hiding it.
    """
    settings = get_settings()
    configured = settings.tesseract_cmd.strip()
    if configured and Path(configured).is_file():
        return configured
    return shutil.which("tesseract") or ""


@lru_cache(maxsize=1)
def engine_info() -> EngineInfo:
    """Inspect the installed engine. Cached: it does not change while running."""
    binary = _binary()
    if not binary:
        return EngineInfo(available=False, error="tesseract binary not found")

    try:
        completed = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            timeout=10,
            check=False,
            text=True,
        )
    except Exception as exc:  # pragma: no cover - environment dependent
        return EngineInfo(available=False, error=f"tesseract did not run: {exc}")

    if completed.returncode != 0:
        return EngineInfo(
            available=False, error=(completed.stderr or "tesseract failed").strip()[:200]
        )

    first_line = (completed.stdout or completed.stderr or "").splitlines()
    version = first_line[0].strip() if first_line else "unknown"

    tessdata = _tessdata_dir()
    languages: list[str] = []
    try:
        listed = subprocess.run(
            [binary, "--list-langs"],
            capture_output=True,
            timeout=10,
            check=False,
            text=True,
        )
        for line in (listed.stdout or "").splitlines():
            line = line.strip()
            if line and " " not in line and line != "List":
                languages.append(line)
    except Exception:  # pragma: no cover
        pass

    if not languages and tessdata.is_dir():
        languages = sorted(p.stem for p in tessdata.glob("*.traineddata"))

    notes: list[str] = []
    configured = get_settings().tesseract_cmd.strip()
    if configured and not Path(configured).is_file():
        notes.append(
            "TESSERACT_CMD points at a file that does not exist on this host; "
            "the tesseract found on PATH is being used instead."
        )

    return EngineInfo(
        available=True,
        version=version,
        languages=sorted(set(languages)),
        tessdata_dir=str(tessdata),
        notes=notes,
    )


def reset_engine_cache() -> None:
    engine_info.cache_clear()


def installed_languages() -> list[str]:
    return list(engine_info().languages)


def normalise_languages(requested: str | None) -> list[str]:
    """Split ``ara+eng`` and verify every part against the installed files."""
    raw = (requested or get_settings().default_languages or "ara").strip()
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if not parts:
        parts = ["ara"]

    info = engine_info()
    if not info.available:
        raise OcrEngineError(info.error or "OCR engine unavailable")

    missing = [p for p in parts if p not in info.languages]
    if missing:
        raise LanguageUnavailable(missing, info.languages)
    return parts


def _configured_engine():
    import pytesseract

    settings = get_settings()
    binary = _binary()
    if binary:
        pytesseract.pytesseract.tesseract_cmd = binary
    if settings.tessdata_prefix:
        import os

        os.environ["TESSDATA_PREFIX"] = settings.tessdata_prefix
    return pytesseract


def image_to_tsv(image, languages: list[str], psm: int, oem: int) -> str:
    """Word-level TSV: the source of text, boxes and confidences in one pass."""
    pytesseract = _configured_engine()
    config = f"--oem {oem} --psm {psm}"
    try:
        return pytesseract.image_to_data(
            image,
            lang="+".join(languages),
            config=config,
            output_type=pytesseract.Output.STRING,
        )
    except Exception as exc:
        raise OcrEngineError(f"tesseract failed: {exc}") from exc


def image_to_hocr(image, languages: list[str], psm: int, oem: int) -> str:
    pytesseract = _configured_engine()
    try:
        return pytesseract.image_to_pdf_or_hocr(
            image,
            lang="+".join(languages),
            config=f"--oem {oem} --psm {psm}",
            extension="hocr",
        ).decode("utf-8", "ignore")
    except Exception as exc:
        raise OcrEngineError(f"tesseract hOCR failed: {exc}") from exc


def image_to_searchable_pdf(image, languages: list[str], psm: int, oem: int) -> bytes:
    pytesseract = _configured_engine()
    try:
        return bytes(
            pytesseract.image_to_pdf_or_hocr(
                image,
                lang="+".join(languages),
                config=f"--oem {oem} --psm {psm}",
                extension="pdf",
            )
        )
    except Exception as exc:
        raise OcrEngineError(f"tesseract PDF failed: {exc}") from exc


def image_to_text(image, languages: list[str], psm: int, oem: int) -> str:
    pytesseract = _configured_engine()
    try:
        return pytesseract.image_to_string(
            image, lang="+".join(languages), config=f"--oem {oem} --psm {psm}"
        )
    except Exception as exc:
        raise OcrEngineError(f"tesseract failed: {exc}") from exc
