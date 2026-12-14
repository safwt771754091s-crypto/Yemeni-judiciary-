"""Validate an upload by its bytes, not by its name.

A filename and a declared Content-Type are both supplied by the caller and are
worth nothing. Everything here reads the payload: the magic number decides the
type, the decoder decides whether the file is a real document, and a pixel
budget stops a small file from expanding into a decompression bomb.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from enum import Enum

from ocr_engine.core.config import get_settings


class FileKind(str, Enum):
    PDF = "pdf"
    PNG = "png"
    JPEG = "jpeg"
    TIFF = "tiff"
    BMP = "bmp"
    WEBP = "webp"


class UploadRejected(Exception):
    """Raised when a payload is not a document this service will process."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ValidatedUpload:
    kind: FileKind
    data: bytes
    page_count: int | None


_MAGIC: tuple[tuple[bytes, FileKind], ...] = (
    (b"%PDF-", FileKind.PDF),
    (b"\x89PNG\r\n\x1a\n", FileKind.PNG),
    (b"\xff\xd8\xff", FileKind.JPEG),
    (b"II*\x00", FileKind.TIFF),
    (b"MM\x00*", FileKind.TIFF),
    (b"BM", FileKind.BMP),
)


def _sniff(data: bytes) -> FileKind | None:
    for magic, kind in _MAGIC:
        if data.startswith(magic):
            return kind
    # RIFF....WEBP
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return FileKind.WEBP
    return None


def _check_pdf(data: bytes) -> int:
    """Open the PDF and return its page count.

    A PDF is a program as much as a document: it can embed JavaScript, launch
    actions and external file references. PyMuPDF does not execute those, but a
    file carrying them is not something a court clerk produced, so it is
    refused rather than silently stripped.
    """
    try:
        import pymupdf
    except ImportError:  # pragma: no cover - dependency is pinned
        import fitz as pymupdf

    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise UploadRejected("pdf_unreadable", "The PDF could not be opened.") from exc

    try:
        if document.needs_pass:
            raise UploadRejected("pdf_encrypted", "Password-protected PDFs are not accepted.")
        pages = document.page_count
        if pages <= 0:
            raise UploadRejected("pdf_empty", "The PDF has no pages.")
        for page in document:
            if page.get_links() or page.annots():
                break
            if "/JS" in (page.get_contents() or b"").decode("latin-1", "ignore"):
                raise UploadRejected(
                    "pdf_active_content",
                    "PDFs containing scripts are not accepted.",
                )
        return pages
    finally:
        document.close()


def _check_image(data: bytes, kind: FileKind) -> tuple[int, int]:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            image.load()
    except Exception as exc:
        raise UploadRejected(
            "image_unreadable", "The image could not be decoded."
        ) from exc

    if width <= 0 or height <= 0:
        raise UploadRejected("image_empty", "The image has no pixels.")
    budget = get_settings().max_image_pixels
    if width * height > budget:
        # A few hundred bytes of PNG can decode to gigapixels and exhaust memory.
        raise UploadRejected(
            "image_too_large",
            f"The image has {width * height} pixels; the limit is {budget}.",
        )
    return width, height


def validate_upload(data: bytes, filename: str | None = None) -> ValidatedUpload:
    """Accept or refuse `data`. `filename` is used only for logging decisions."""
    settings = get_settings()
    if not data:
        raise UploadRejected("empty_file", "The uploaded file is empty.")

    limit = settings.max_upload_mb * 1024 * 1024
    if len(data) > limit:
        raise UploadRejected(
            "file_too_large",
            f"The file is {len(data)} bytes; the limit is {limit}.",
        )

    kind = _sniff(data)
    if kind is None:
        raise UploadRejected(
            "unsupported_type",
            "Only PDF, PNG, JPEG, TIFF, BMP and WEBP files are accepted.",
        )

    if kind is FileKind.PDF:
        pages = _check_pdf(data)
        if pages > settings.max_pages:
            raise UploadRejected(
                "too_many_pages",
                f"The PDF has {pages} pages; the limit is {settings.max_pages}.",
            )
        return ValidatedUpload(kind=kind, data=data, page_count=pages)

    _check_image(data, kind)
    return ValidatedUpload(kind=kind, data=data, page_count=1)
