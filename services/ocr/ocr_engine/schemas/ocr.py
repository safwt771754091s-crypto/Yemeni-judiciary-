"""Request and response models.

The response keeps the raw recognised text and a separate normalised form used
only for searching. A court document must be quoted as it was printed, so the
normalised text is never a substitute for `text`.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class JobStatus(str, Enum):
    DONE = "done"
    PARTIAL = "partial"
    FAILED = "failed"


class BoundingBox(BaseModel):
    x: int = Field(description="Left edge in pixels, from the page origin")
    y: int = Field(description="Top edge in pixels, from the page origin")
    width: int
    height: int


class Word(BaseModel):
    text: str
    bbox: BoundingBox
    confidence: float = Field(ge=0.0, le=1.0)


class Line(BaseModel):
    line_number: int
    text: str
    bbox: BoundingBox
    words: list[Word] = Field(default_factory=list)
    # Whether this line's words run right to left. A page can hold both.
    rtl: bool = True


class TableCell(BaseModel):
    row: int
    column: int
    bbox: BoundingBox
    text: str = ""


class Table(BaseModel):
    bbox: BoundingBox
    rows: int
    columns: int
    cells: list[TableCell] = Field(default_factory=list)


class PageLayout(BaseModel):
    page_number: int
    width: int
    height: int
    lines: list[Line] = Field(default_factory=list)
    text: str = ""
    mean_confidence: float = 0.0
    column_count: int = 1
    tables: list[Table] = Field(default_factory=list)


class PageResult(BaseModel):
    page_number: int
    text: str
    normalized_text: str = Field(
        default="",
        description=(
            "Search-only form: Arabic presentation forms folded, diacritics and "
            "tatweel removed, digits unified. Never display or quote this; use text."
        ),
    )
    method: Literal["text_layer", "ocr", "unreadable"] = "ocr"
    mean_confidence: float = 0.0
    width: int = 0
    height: int = 0
    lines: list[Line] = Field(default_factory=list)
    tables: list[Table] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ProcessingOptions(BaseModel):
    """Per-request processing choices, all inside limits the server enforces."""

    detect_orientation: bool = True
    deskew: bool = True
    denoise: bool = False
    threshold: bool = False
    tables: bool = False
    return_hocr: bool = False
    return_searchable_pdf: bool = False
    psm: int | None = Field(default=None, ge=0, le=13)
    dpi: int | None = Field(default=None, ge=100, le=600)


class ParseResponse(BaseModel):
    request_id: str
    status: JobStatus
    tenant_id: str
    page_count: int
    pages: list[PageResult]
    raw_text: str = Field(description="All pages joined, exactly as recognised.")
    languages: list[str]
    engine: str
    processing_ms: int
    warnings: list[str] = Field(default_factory=list)
    artifacts: dict[str, str] = Field(
        default_factory=dict,
        description="Artifact name to download path. Empty when none was requested.",
    )


class Capabilities(BaseModel):
    engine: str
    version: str
    languages: list[str]
    default_languages: list[str]
    rtl_supported: bool
    max_upload_mb: int
    max_pages: int
    max_image_pixels: int
    supported_types: list[str]
    options: list[str]
    normalization: str
    storage: Literal["none", "ephemeral"] = "none"


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str
    version: str


class ReadinessResponse(BaseModel):
    status: Literal["ready", "degraded"]
    checks: dict[str, bool]
    details: dict[str, str] = Field(default_factory=dict)


class NormalizeRequest(BaseModel):
    text: str = Field(max_length=200_000)


class NormalizeResponse(BaseModel):
    raw: str
    normalized: str


class ErrorResponse(BaseModel):
    request_id: str
    error: str = Field(description="Stable machine code, safe to branch on.")
    message: str = Field(description="Human text. Never contains internal detail.")

    @field_validator("error")
    @classmethod
    def _no_whitespace(cls, value: str) -> str:
        return value.strip()
