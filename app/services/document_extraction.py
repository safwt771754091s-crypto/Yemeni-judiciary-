"""Text extraction from case files, including Arabic OCR for scanned filings.

Yemeni court papers arrive in every shape: typed PDFs, scanned images of a
typewriter page, Word documents, photographs of a hand-carried file. The intake
endpoint must read all of them, because a case cannot be analysed from metadata
alone.

Extraction strategy, per format:

* PDF - the embedded text layer is used when it is substantial. Pages whose text
  layer is empty or tiny (a scanned page) are rendered at ``OCR_DPI`` and passed
  to Tesseract with the Arabic model. This per-page decision matters: mixed
  filings (a typed cover sheet stapled to scanned annexes) are common, and
  OCR-ing a page that already has good text only degrades it.
* Images (png/jpg/tiff/bmp/webp) - OCR directly.
* DOCX - the XML parts are read from the zip with the standard library, so no
  extra dependency is needed; paragraphs and table cells are both kept.
* Plain text / markdown / CSV / JSON - decoded directly.

Every function degrades instead of raising: one unreadable page must not lose
the rest of the file. The caller receives the text plus a list of warnings.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import settings
from app.core.logging import get_logger
from app.core.text_utils import normalize_arabic

logger = get_logger(__name__)

PDF_SUFFIXES = {".pdf"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif"}
DOCX_SUFFIXES = {".docx"}
TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".json", ".rtf"}

SUPPORTED_SUFFIXES = PDF_SUFFIXES | IMAGE_SUFFIXES | DOCX_SUFFIXES | TEXT_SUFFIXES

# Bound decompression and image allocation for untrusted case-file uploads.
_PDF_MAX_PAGES = 300
_DOCX_XML_MAX_PARTS = 256
_DOCX_XML_MAX_PART_BYTES = 20 * 1024 * 1024
_DOCX_XML_MAX_TOTAL_BYTES = 50 * 1024 * 1024
_IMAGE_MAX_PIXELS = 40_000_000

# Strips the <w:t> runs out of DOCX XML while keeping paragraph boundaries.
_DOCX_PARAGRAPH = re.compile(r"<w:p[ >].*?</w:p>", re.DOTALL)
_DOCX_TEXT = re.compile(r"<w:t[^>]*>(.*?)</w:t>", re.DOTALL)
_XML_ENTITIES = (
    ("&amp;", "&"),
    ("&lt;", "<"),
    ("&gt;", ">"),
    ("&quot;", '"'),
    ("&apos;", "'"),
)


class ExtractionError(Exception):
    """Raised only when a file cannot be read at all."""


@dataclass(slots=True)
class ExtractedPage:
    number: int
    text: str
    method: str  # "text" | "ocr" | "native"


@dataclass(slots=True)
class ExtractionResult:
    filename: str
    suffix: str
    text: str
    pages: list[ExtractedPage] = field(default_factory=list)
    page_count: int = 0
    used_ocr: bool = False
    char_count: int = 0
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def _tesseract_available() -> bool:
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        languages = set(pytesseract.get_languages(config="") or [])
        wanted = {lang.strip() for lang in settings.ocr_languages.split("+") if lang.strip()}
        return wanted.issubset(languages)
    except Exception:  # pragma: no cover - depends on the host image
        return False


def _gemini_available() -> bool:
    return bool(settings.gemini_api_key)


def _remote_ocr_available() -> bool:
    return bool(settings.ocr_service_url and settings.ocr_service_token)


def _remote_ocr_health() -> dict[str, object]:
    """Probe the configured private OCR worker instead of trusting its URL alone."""
    import json
    import urllib.request

    if not _remote_ocr_available():
        return {"configured": False, "available": False}

    base = str(settings.ocr_service_url).rstrip("/")
    request = urllib.request.Request(base + "/health", method="GET")
    try:
        timeout = min(max(float(settings.ocr_service_timeout_seconds), 1.0), 3.0)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            return {
                "configured": True,
                "available": False,
                "error": "worker_not_ready",
            }
        return {
            "configured": True,
            "available": True,
            "service": payload.get("service", "private-ocr"),
            "engine": payload.get("engine"),
            "model": payload.get("model"),
            "model_available": payload.get("model_available"),
            "tesseract_fallback_available": payload.get("tesseract_fallback_available"),
        }
    except Exception as exc:
        return {
            "configured": True,
            "available": False,
            "error": type(exc).__name__,
        }


def _ocr_available() -> bool:
    return settings.ocr_enabled and (
        _tesseract_available() or _remote_ocr_available() or _gemini_available()
    )


def ocr_status() -> dict[str, object]:
    """Report whether a real OCR engine is ready in this deployment."""
    if not settings.ocr_enabled:
        return {"enabled": False, "available": False, "engines": [], "languages": []}
    engines: list[str] = []
    version = None
    languages: list[str] = []
    if _tesseract_available():
        try:
            import pytesseract

            version = str(pytesseract.get_tesseract_version())
            languages = sorted(pytesseract.get_languages(config="") or [])
            engines.append("tesseract")
        except Exception:
            pass
    remote_health = _remote_ocr_health() if _remote_ocr_available() else {
        "configured": False,
        "available": False,
    }
    if remote_health.get("available"):
        engines.append("private-ocr")
    if _gemini_available():
        engines.append("gemini-vision")
    configured_engines = list(engines)
    if remote_health.get("configured") and not remote_health.get("available"):
        configured_engines.append("private-ocr (غير مستجيب)")
    return {
        "enabled": True,
        "available": bool(engines),
        "engines": engines,
        "configured_engines": configured_engines,
        "remote_service": remote_health,
        "version": version,
        "languages": languages,
        "provider": engines[0] if engines else None,
        "error": (
            None
            if engines
            else "لا يوجد محرّك OCR متحقق من جاهزيته: افحص خدمة OCR الخاصة أو إعداد Gemini أو Tesseract العربي."
        ),
    }


def _gemini_ocr_image(image: object) -> str:
    """Transcribe a scanned court page with Gemini Vision (server-side only)."""
    import base64
    import json
    import urllib.error
    import urllib.request

    from PIL import Image

    if not settings.gemini_api_key:
        raise RuntimeError("Gemini OCR is not configured")
    prepared = image.convert("RGB") if getattr(image, "mode", "RGB") != "RGB" else image.copy()
    prepared.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    prepared.save(buffer, format="JPEG", quality=88, optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    prompt = (
        "اقرأ هذه الصفحة من مستند قضائي يمني وانسخ النص العربي حرفياً قدر الإمكان. "
        "حافظ على ترتيب الأسطر والأرقام والتواريخ وأرقام المواد وأسماء الأطراف. "
        "لا تلخص ولا تستنتج ولا تضف أي كلمة غير ظاهرة. ضع [غير مقروء] فقط عند تعذر "
        "تمييز جزء من النص. أعد النص المستخرج فقط."
    )
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/jpeg", "data": encoded}},
            ]
        }],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 8192},
    }
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_ocr_model}:generateContent"
    )
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": settings.gemini_api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.gemini_ocr_timeout_seconds) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Google's response body contains the actionable API error. Never log
        # request headers, URL parameters, or credentials.
        try:
            raw_error = exc.read(2048).decode("utf-8", errors="replace")
            parsed_error = json.loads(raw_error) if raw_error else {}
            detail = (
                (parsed_error.get("error") or {}).get("message")
                if isinstance(parsed_error, dict)
                else None
            )
        except Exception:
            detail = None
        detail = " ".join(str(detail or "").split())[:400]
        message = f"Gemini Vision OCR returned HTTP {exc.code}"
        if detail:
            message += f": {detail}"
        raise RuntimeError(message) from None
    candidates = result.get("candidates") or []
    parts = (candidates[0].get("content") or {}).get("parts") or [] if candidates else []
    text = "\n".join(str(part.get("text", "")) for part in parts if part.get("text"))
    if not text.strip():
        raise RuntimeError("Gemini Vision OCR returned no text")
    return text


def _ocr_image(image: object) -> str:
    """Run the configured primary OCR engine, then local fallbacks."""
    remote_error: Exception | None = None

    # A dedicated local vision model (Nuqta) can be selected as primary.
    # This is important on the self-hosted stack, whose API container also has
    # Tesseract installed for compatibility and emergency fallback.
    if _remote_ocr_available():
        try:
            text = _remote_ocr_image(image)
            if text.strip():
                return text
            remote_error = RuntimeError("خدمة OCR الأساسية أعادت نصاً فارغاً")
        except Exception as exc:
            remote_error = exc
            logger.warning("Primary private OCR failed; trying local fallback: %s", exc)

    if _tesseract_available():
        try:
            import pytesseract

            config = f"--psm {settings.ocr_psm}"
            text = pytesseract.image_to_string(
                image, lang=settings.ocr_languages, config=config
            )
            # Keep every non-empty OCR result here. The PDF page-quality gate
            # (usable_text) decides whether a short transcription is sufficient;
            # image uploads have no later gate and must not lose short documents.
            if text.strip():
                return text
        except Exception as exc:
            logger.warning("Tesseract OCR failed; trying secondary OCR: %s", exc)

    # Do not call the private worker as an automatic secondary fallback.
    # On scanned multi-page PDFs, a cold/unavailable worker multiplied its
    # timeout by the page count before Gemini Vision could be reached.
    # It remains available when explicitly configured as the primary engine.
    if _gemini_available():
        try:
            return _gemini_ocr_image(image)
        except Exception as gemini_error:
            if remote_error is not None:
                raise RuntimeError(
                    "فشل محرّكا OCR؛ الخدمة الخاصة: "
                    f"{str(remote_error)[:250]}؛ Gemini Vision: {str(gemini_error)[:250]}"
                ) from None
            raise

    if remote_error is not None:
        raise RuntimeError(
            f"فشلت خدمة OCR الخاصة ولا يوجد بديل Gemini مضبوط: {remote_error}"
        ) from None
    raise RuntimeError("لا يوجد محرّك OCR متاح على الخادم")

def _remote_ocr_image(image: object) -> str:
    """Send one rasterized page to the private, stateless Docker OCR worker."""
    import json
    import urllib.error
    import urllib.request
    import uuid

    from PIL import Image

    buffer = io.BytesIO()
    prepared = image.convert("RGB") if getattr(image, "mode", "RGB") != "RGB" else image.copy()
    try:
        prepared.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
        prepared.save(buffer, format="PNG", optimize=True)
    finally:
        prepared.close()
    boundary = "ocr-" + uuid.uuid4().hex
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="page.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode("ascii") + buffer.getvalue() + f"\r\n--{boundary}--\r\n".encode("ascii")
    base = str(settings.ocr_service_url).rstrip("/")
    request = urllib.request.Request(
        base + "/v1/ocr",
        data=body,
        headers={
            "Authorization": f"Bearer {settings.ocr_service_token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        # Honour the configured OCR budget (Nuqta vision inference can take
        # tens of seconds per page) while keeping each serverless request bounded.
        timeout = min(max(float(settings.ocr_service_timeout_seconds), 1.0), 60.0)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"خدمة OCR الخاصة أعادت HTTP {exc.code}") from None
    except Exception as exc:
        raise RuntimeError(f"تعذر الاتصال بخدمة OCR الخاصة: {type(exc).__name__}") from None
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str):
        raise RuntimeError("استجابة خدمة OCR الخاصة غير صالحة")
    return text


def _clean_page_text(text: str) -> str:
    """Tidy OCR output without altering the words.

    OCR emits ragged line breaks, stray control characters and runs of spaces.
    Normalising whitespace is safe; anything that touched letters or digits
    would corrupt a verbatim quote, so nothing else is changed here.
    """
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x0c", "\n")
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    # Collapse runs of blank lines to a single separator.
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def extract_from_bytes(
    filename: str, data: bytes, *, content_type: str | None = None
) -> ExtractionResult:
    """Extract text from an uploaded file, choosing the strategy by suffix."""
    suffix = Path(filename or "").suffix.lower()
    result = ExtractionResult(filename=filename, suffix=suffix, text="")
    if not data:
        result.error = "الملف فارغ"
        return result
    try:
        if suffix in PDF_SUFFIXES:
            _extract_pdf(data, result)
        elif suffix in IMAGE_SUFFIXES:
            _extract_image(data, result)
        elif suffix in DOCX_SUFFIXES:
            _extract_docx(data, result)
        elif suffix in TEXT_SUFFIXES or (content_type or "").startswith("text/"):
            _extract_plain(data, result)
        else:
            # Last resort: sniff the magic bytes rather than trusting the name.
            if data[:4] == b"%PDF":
                _extract_pdf(data, result)
            elif data[:4] == b"PK\x03\x04":
                _extract_docx(data, result)
            else:
                result.error = (
                    f"صيغة الملف «{suffix or 'غير معروفة'}» غير مدعومة. "
                    f"الصيغ المدعومة: {', '.join(sorted(SUPPORTED_SUFFIXES))}"
                )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(
            "document extraction failed",
            extra={"filename": filename, "error": str(exc)},
        )
        result.error = f"تعذّر استخراج النص من الملف: {exc}"

    result.text = _clean_page_text(result.text)
    result.char_count = len(result.text)
    result.page_count = result.page_count or len(result.pages)
    result.used_ocr = any(p.method == "ocr" for p in result.pages)
    if not result.error and result.char_count == 0:
        result.warnings.append(
            "لم يُستخرج أي نص من الملف؛ إن كان مستنداً ممسوحاً ضوئياً فتأكد من تفعيل "
            "خدمة التعرّف الضوئي (OCR)."
        )
    return result


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #
def _letter_count(text: str) -> int:
    """Count characters that carry meaning, ignoring separators and punctuation."""
    return sum(
        1
        for ch in text
        if ch.isalpha() or ("\u0660" <= ch <= "\u0669") or ch.isdigit()
    )


def usable_text(text: str) -> bool:
    """Whether a page's text layer carries real content worth keeping.

    A length test alone is not enough. A PDF whose embedded font has no
    Unicode map extracts as runs of separators ("······· ·······") or as a
    string of replacement characters: it is long, and it is worthless. Such a
    page must be OCR'd, which is the whole point of the per-page decision, so
    the gate asks for *letters* rather than for characters.
    """
    if not text:
        return False
    # A scanned page that OCR'd to a few stray characters is not usable either.
    return _letter_count(text) >= settings.pdf_text_min_chars


def _extract_pdf(data: bytes, result: ExtractionResult) -> None:
    try:
        import pymupdf
    except ImportError:  # pragma: no cover - older installs expose ``fitz``
        import fitz as pymupdf

    document = pymupdf.open(stream=data, filetype="pdf")
    try:
        result.page_count = document.page_count
        if result.page_count > _PDF_MAX_PAGES:
            raise ExtractionError(
                f"ملف PDF يتجاوز الحد الآمن البالغ {_PDF_MAX_PAGES} صفحة. "
                "يرجى تقسيم الملف إلى أجزاء أصغر."
            )
        ocr_pages: list[int] = []
        unreadable_pages: list[int] = []
        ocr_errors: list[str] = []
        for index in range(document.page_count):
            page = document.load_page(index)
            text = _clean_page_text(page.get_text("text") or "")
            method = "text"
            if not usable_text(text) and _ocr_available():
                ocr_text = _ocr_pdf_page(page, pymupdf, ocr_errors)
                if usable_text(ocr_text) or len(ocr_text) > len(text):
                    text, method = ocr_text, "ocr"
                    ocr_pages.append(index + 1)
                elif _letter_count(text) > 0:
                    # Thin but genuine: a short page keeps its layer. Flagging
                    # it would hide real content behind a "could not read" note.
                    pass
                else:
                    # No letters at all and OCR recovered nothing: the page is a
                    # picture of marks. Keeping the layer would hand the
                    # pipeline a run of dots and call it text, and the clerk
                    # would never learn the page was not read.
                    text, method = "", "unreadable"
                    unreadable_pages.append(index + 1)
            elif _letter_count(text) == 0:
                unreadable_pages.append(index + 1)
            result.pages.append(ExtractedPage(number=index + 1, text=text, method=method))
        result.text = "\n\n".join(p.text for p in result.pages if p.text)
        if ocr_pages:
            result.warnings.append(
                "تم استخدام التعرّف الضوئي (OCR) على الصفحات: "
                + "، ".join(str(n) for n in ocr_pages)
                + ". النص المستخرج قد يحتمل أخطاءً في النقل؛ يُرجى مطابقته مع الأصل."
            )
        if ocr_errors:
            details = "؛ ".join(dict.fromkeys(ocr_errors))[:800]
            result.warnings.append(
                "تعذر إكمال OCR لبعض الصفحات. تفاصيل المحرك: " + details
            )
        if unreadable_pages:
            pages = "، ".join(str(n) for n in unreadable_pages)
            result.warnings.append(
                f"تعذّرت قراءة الصفحات: {pages}. لا نص صالح فيها ولم يُستخرج منها شيء "
                "بالتعرّف الضوئي؛ يُرجى إعادة تصويرها بجودة أعلى أو إدخال نصها يدوياً."
            )
    finally:
        document.close()


def _ocr_pdf_page(
    page: object, pymupdf_module: object, errors: list[str] | None = None
) -> str:
    try:
        import pymupdf

        rect = page.rect
        scale = settings.ocr_dpi / 72
        if rect.width <= 0 or rect.height <= 0 or rect.width * rect.height * scale * scale > _IMAGE_MAX_PIXELS:
            message = "أبعاد صفحة PDF تتجاوز الحد الآمن للتصيير قبل OCR."
            if errors is not None:
                errors.append(message)
            return ""
        pixmap = page.get_pixmap(dpi=settings.ocr_dpi, colorspace=pymupdf.csGRAY)
        image = _pixmap_to_image(pixmap)
        return _clean_page_text(_ocr_image(image))
    except Exception as exc:
        # Preserve the actionable provider error (not credentials) for the
        # intake response; a Gemini HTTP 429 must not become a generic blank page.
        message = " ".join(str(exc).split())[:400]
        logger.warning("pdf page OCR failed: %s", message)
        if errors is not None and message:
            errors.append(message)
        return ""


def _pixmap_to_image(pixmap: object) -> object:
    from PIL import Image

    mode = "L" if getattr(pixmap, "n", 3) == 1 else "RGB"
    return Image.frombytes(mode, (pixmap.width, pixmap.height), pixmap.samples)


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #
def _extract_image(data: bytes, result: ExtractionResult) -> None:
    if not settings.ocr_enabled:
        result.error = "خدمة التعرّف الضوئي (OCR) معطّلة؛ لا يمكن قراءة ملف صورة."
        return
    if not _ocr_available():
        result.error = (
            "لا يوجد محرّك OCR جاهز على الخادم؛ يلزم Tesseract مع اللغة العربية أو GEMINI_API_KEY."
        )
        return
    from PIL import Image

    image = Image.open(io.BytesIO(data))
    width, height = image.size
    if width <= 0 or height <= 0 or width * height > _IMAGE_MAX_PIXELS:
        image.close()
        raise ExtractionError(
            "أبعاد الصورة تتجاوز الحد الآمن للمعالجة (40 مليون بكسل). "
            "يرجى تصغير الصورة أو تقسيمها."
        )
    if image.mode not in ("L", "RGB"):
        image = image.convert("RGB")
    text = _clean_page_text(_ocr_image(image))
    result.pages.append(ExtractedPage(number=1, text=text, method="ocr"))
    result.text = text
    result.page_count = 1
    result.warnings.append(
        "نُفِّذ التعرّف الضوئي (OCR) على الصورة. النص المستخرج قد يحتمل أخطاءً في النقل؛ "
        "يُرجى مطابقته مع الأصل قبل الاعتماد عليه."
    )


# --------------------------------------------------------------------------- #
# DOCX (standard library only)
# --------------------------------------------------------------------------- #
def _extract_docx(data: bytes, result: ExtractionResult) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml_infos = [
            info for info in archive.infolist()
            if info.filename.startswith("word/") and info.filename.endswith(".xml")
        ]
        if len(xml_infos) > _DOCX_XML_MAX_PARTS:
            raise ExtractionError("ملف Word يحتوي على عدد غير آمن من أجزاء XML.")
        if any(info.file_size > _DOCX_XML_MAX_PART_BYTES for info in xml_infos):
            raise ExtractionError("أحد أجزاء ملف Word أكبر من الحد الآمن لفك الضغط.")
        if sum(info.file_size for info in xml_infos) > _DOCX_XML_MAX_TOTAL_BYTES:
            raise ExtractionError("إجمالي محتوى XML في ملف Word يتجاوز الحد الآمن.")
        names = [info.filename for info in xml_infos]
        document_parts = [n for n in names if n == "word/document.xml"]
        if not document_parts:
            document_parts = [n for n in names if n.startswith("word/document")]
        if not document_parts:
            raise ExtractionError("ملف Word لا يحتوي على مستند قابل للقراءة")
        chunks: list[str] = []
        for name in document_parts:
            xml = archive.read(name).decode("utf-8", errors="ignore")
            for paragraph in _DOCX_PARAGRAPH.findall(xml):
                text = "".join(_DOCX_TEXT.findall(paragraph))
                for entity, char in _XML_ENTITIES:
                    text = text.replace(entity, char)
                text = text.strip()
                if text:
                    chunks.append(text)
        # Header/footer text often carries the court and case number.
        for name in names:
            if name.startswith("word/header") or name.startswith("word/footer"):
                xml = archive.read(name).decode("utf-8", errors="ignore")
                for paragraph in _DOCX_PARAGRAPH.findall(xml):
                    text = "".join(_DOCX_TEXT.findall(paragraph)).strip()
                    if text:
                        chunks.append(text)
    result.text = "\n".join(chunks)
    result.pages.append(ExtractedPage(number=1, text=result.text, method="native"))
    result.page_count = 1


# --------------------------------------------------------------------------- #
# Plain text
# --------------------------------------------------------------------------- #
def _extract_plain(data: bytes, result: ExtractionResult) -> None:
    for encoding in ("utf-8", "utf-8-sig", "cp1256", "latin-1"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - latin-1 never fails
        text = data.decode("utf-8", errors="replace")
    result.text = text
    result.pages.append(ExtractedPage(number=1, text=text, method="native"))
    result.page_count = 1


# --------------------------------------------------------------------------- #
# Helpers used by the intake layer
# --------------------------------------------------------------------------- #
def guess_evidence_type(filename: str) -> str:
    """Map a filename to the platform's evidence-type vocabulary."""
    suffix = Path(filename or "").suffix.lower()
    stem = Path(filename or "").stem
    lowered = f"{stem} {suffix}".lower()
    if suffix in PDF_SUFFIXES or suffix in DOCX_SUFFIXES:
        if any(word in lowered for word in ("عقد", "contract", "اتفاق")):
            return "contract"
        if any(word in lowered for word in ("سند", "ايصال", "إيصال", "receipt", "فاتورة")):
            return "receipt"
        if any(word in lowered for word in ("محضر", "تقرير", "خبرة", "خبير", "report")):
            return "expert"
        return "document"
    if suffix in IMAGE_SUFFIXES:
        return "photo"
    if suffix in {".mp3", ".wav", ".m4a", ".ogg"}:
        return "audio"
    if suffix in {".mp4", ".mov", ".avi", ".mkv"}:
        return "video"
    return "document"


def looks_arabic(text: str) -> bool:
    """True when a sample of the text is predominantly Arabic script."""
    sample = text[:4000]
    if not sample.strip():
        return False
    arabic = len(re.findall(r"[\u0621-\u064A]", sample))
    return arabic >= max(5, len(sample) * 0.15)


def quality_of(text: str, *, used_ocr: bool) -> str:
    """Coarse text-quality grade, mirroring the corpus ``text_quality`` field.

    OCR output is never graded "high": even a clean scan can silently mistype a
    digit, and an article number is exactly the thing a judgment cites.
    """
    normalized = normalize_arabic(text)
    if used_ocr:
        return "medium" if len(normalized) > 200 else "low"
    return "high" if len(normalized) > 80 else "low"


def render_pdf_pages_for_queue(data: bytes, *, dpi: int = 180, max_pages: int = 100) -> list[bytes]:
    """Render a bounded PDF into PNG page images for the Cloudflare OCR queue."""
    try:
        import pymupdf
    except ImportError:  # pragma: no cover
        import fitz as pymupdf
    if not data or not data.startswith(b"%PDF-"):
        raise ExtractionError("الملف ليس PDF صالحاً")
    pdf = pymupdf.open(stream=data, filetype="pdf")
    try:
        if pdf.page_count < 1 or pdf.page_count > max_pages:
            raise ExtractionError(f"عدد صفحات PDF يجب ألا يتجاوز {max_pages} صفحة للمعالجة الخلفية")
        rendered: list[bytes] = []
        for index in range(pdf.page_count):
            page = pdf.load_page(index)
            rect = page.rect
            scale = dpi / 72
            if rect.width <= 0 or rect.height <= 0 or rect.width * rect.height * scale * scale > _IMAGE_MAX_PIXELS:
                raise ExtractionError(f"أبعاد الصفحة {index + 1} تتجاوز الحد الآمن للتصيير")
            pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            image = _pixmap_to_image(pixmap)
            try:
                output = io.BytesIO()
                image.save(output, format="PNG", optimize=True)
                payload = output.getvalue()
            finally:
                image.close()
            if not payload or len(payload) > 12 * 1024 * 1024:
                raise ExtractionError(f"حجم صورة الصفحة {index + 1} غير صالح للمعالجة")
            rendered.append(payload)
        return rendered
    finally:
        pdf.close()



def ocr_page_image_bytes(data: bytes) -> str:
    """Transcribe one queue-rendered PNG with local Tesseract only.

    This deliberately bypasses remote OCR and Gemini fallbacks: the asynchronous
    Cloudflare intake path has one deterministic, open-source OCR engine.
    """
    if not settings.ocr_enabled:
        raise ExtractionError("خدمة OCR معطّلة")
    if not _tesseract_available():
        raise ExtractionError("Tesseract مع ملفات اللغة العربية والإنجليزية غير جاهز")
    from PIL import Image

    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        raise ExtractionError("صورة صفحة PDF غير صالحة") from exc
    try:
        width, height = image.size
        if width <= 0 or height <= 0 or width * height > _IMAGE_MAX_PIXELS:
            raise ExtractionError("أبعاد صورة الصفحة تتجاوز الحد الآمن")
        if image.mode not in ("L", "RGB"):
            converted = image.convert("RGB")
            image.close()
            image = converted
        import pytesseract

        text = pytesseract.image_to_string(
            image, lang=settings.ocr_languages, config=f"--psm {settings.ocr_psm}"
        )
        cleaned = _clean_page_text(text)
        if not cleaned:
            raise ExtractionError("Tesseract لم يستخرج نصاً من الصفحة")
        return cleaned
    finally:
        image.close()
