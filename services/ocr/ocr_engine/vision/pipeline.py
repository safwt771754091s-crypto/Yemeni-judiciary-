"""The extraction pipeline.

A page is read once, by whichever method can read it: an embedded text layer
when it is trustworthy, OCR otherwise. Trust is decided per page, not per
document, because a filing routinely mixes typed cover pages with photographed
exhibits.

A page that yields nothing is reported as ``unreadable`` with a warning. It is
never silently dropped and never filled with placeholder text: a clerk must be
able to see that a page was not read.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace

from ocr_engine.core.config import get_settings
from ocr_engine.schemas.ocr import (
    BoundingBox,
    PageResult,
    ProcessingOptions,
    Table,
    TableCell,
)
from ocr_engine.vision import engine, layout, normalize, preprocess, tables
from ocr_engine.vision.validation import FileKind, ValidatedUpload

logger = logging.getLogger("ocr.pipeline")


class ExtractionFailed(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _letter_count(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def _ink_coverage(image, page_layout) -> float:
    """Fraction of the page's ink that the recognised word boxes cover.

    This is how a dropped line is detected without knowing the text. Tesseract
    can classify a page as two columns and silently return only one of them, or
    drop the last paragraphs; in both cases the words it did return are genuine
    and the confidence is high, so nothing looks wrong. What is wrong is that
    large areas of ink have no word on them.

    Ink is counted on a coarse grid so that a few stray specks do not dominate.
    """
    import numpy as np

    array = np.array(image.convert("L"))
    if array.size == 0:
        return 0.0

    height, width = array.shape[:2]
    cells = 40
    grid = np.zeros((cells, cells), dtype=bool)
    step_y, step_x = max(1, height // cells), max(1, width // cells)
    # A cell counts as ink when it holds more than a light speck of dark pixels.
    dark = array < 160
    for row in range(cells):
        for col in range(cells):
            block = dark[row * step_y : (row + 1) * step_y, col * step_x : (col + 1) * step_x]
            if block.size and block.mean() > 0.01:
                grid[row, col] = True
    ink_cells = int(grid.sum())
    if ink_cells == 0:
        return 1.0

    covered = np.zeros((cells, cells), dtype=bool)
    for line in page_layout.lines:
        for word in line.words:
            x0 = int(word.bbox.x / max(1, width) * cells)
            x1 = int((word.bbox.x + word.bbox.width) / max(1, width) * cells)
            y0 = int(word.bbox.y / max(1, height) * cells)
            y1 = int((word.bbox.y + word.bbox.height) / max(1, height) * cells)
            covered[
                max(0, y0) : min(cells, max(y0 + 1, y1)),
                max(0, x0) : min(cells, max(x0 + 1, x1)),
            ] = True
    return float((covered & grid).sum()) / ink_cells


def _text_bands(image) -> list[list[int]]:
    """Row ranges that hold a text line, top to bottom.

    Projecting the ink onto the horizontal axis turns each line into one
    contiguous band. Bands a few pixels apart are one line split by its own
    diacritics and descenders, so they are merged with a threshold that follows
    the glyph height rather than a constant.

    Bands far shorter than a glyph are specks, not lines: a scan has stray dark
    pixels on almost every row, and reading each one as a line invents text.
    """
    import numpy as np

    array = np.array(image.convert("L"))
    if array.size == 0:
        return []

    height, width = array.shape[:2]
    row_ink = (array < 160).sum(axis=1)
    # A row is part of a text line when it holds more than a stray speck.
    is_text_row = row_ink > max(2, int(width * 0.002))

    bands: list[tuple[int, int]] = []
    start = None
    for index, filled in enumerate(is_text_row):
        if filled and start is None:
            start = index
        elif not filled and start is not None:
            bands.append((start, index))
            start = None
    if start is not None:
        bands.append((start, height))
    if not bands:
        return []

    heights = [bottom - top for top, bottom in bands]
    median_height = sorted(heights)[len(heights) // 2]
    gap = max(2, median_height // 3)
    merged: list[list[int]] = []
    for band in bands:
        if merged and band[0] - merged[-1][1] <= gap:
            merged[-1][1] = band[1]
        else:
            merged.append([band[0], band[1]])

    # Judge the survivors by the tallest band, which is a real text line even on
    # a noisy page, so one-pixel specks cannot lower the bar for themselves.
    tallest = max(bottom - top for top, bottom in merged)
    minimum = max(3, tallest // 4)
    return [band for band in merged if band[1] - band[0] >= minimum]


def _unread_rows(image, page_layout) -> float:
    """Fraction of text rows in the image that have no recognised word on them.

    Ink coverage is an area measure, so a page can score well while one short
    line — a case number, a heading — is missing entirely: a short line is a
    small share of the page's ink. A band with no word box over it is a line
    that was dropped, however short it was.
    """
    bands = _text_bands(image)
    if not bands:
        return 0.0

    word_rows = [
        (word.bbox.y, word.bbox.y + word.bbox.height)
        for line in page_layout.lines
        for word in line.words
    ]
    unread = sum(
        1
        for top, bottom in bands
        if not any(w_top < bottom and w_bottom > top for w_top, w_bottom in word_rows)
    )
    return unread / len(bands)


MIN_COVERAGE = 0.35

# One text line in twenty unread is worth a second pass. Below that the "unread
# band" is usually a rule, a stamp or a signature flourish rather than text.
MAX_UNREAD_ROWS = 0.05

# A pass must read this much more before it replaces the current one, so that
# noise between two equally good readings cannot swap the result.
SCORE_MARGIN = 0.10

# Segmentation modes tried when the chosen one leaves ink unread. 4 is a single
# column of variable-size text, 6 a uniform block, 11 sparse text. Trying all
# three costs one extra recognition pass per page and removes the need to know
# in advance which layout a given court uses.
_ALTERNATIVE_PSM = (3, 4, 6, 11)

# Modes for a crop that is already one line. 7 assumes a single uniform line and
# 8 treats the crop as one word; 8 is the one that keeps the leading (ال) of a
# diacritized word, which the page-level modes lose. Neither runs layout
# analysis, which is the stage that drops short lines in the first place.
_LINE_PSM = (7, 8)

# A recovered line must be read at least this confidently. Measured on a noisy
# scan: real dropped lines read at 0.94-0.95, noise specks at 0.27-0.40.
LINE_CONFIDENCE = 0.5

# A candidate must beat the current read by this much to replace it, so that
# rounding in the ink grid cannot swap in a different-but-equal reading.
COVERAGE_MARGIN = 0.03


def _usable_text_layer(text: str) -> bool:
    """Decide whether an embedded layer is real text or a page of artefacts.

    Scanned PDFs frequently carry a layer of a few stray characters produced by
    a fax header or an OCR that ran years ago. That layer is worse than none:
    it makes the page look read.
    """
    settings = get_settings()
    stripped = text.strip()
    if len(stripped) < settings.pdf_text_min_chars:
        return False
    letters = _letter_count(stripped)
    if letters == 0:
        return False
    # A layer that is mostly digits and punctuation is a page of marks.
    return letters / max(1, len(stripped)) >= 0.3


@dataclass(frozen=True)
class _Pass:
    """One recognition pass, with the numbers needed to judge it.

    `unread` is the fraction of text lines with no word on them, `coverage` the
    fraction of page ink under a word box, and `score` the letters read, weighted
    by confidence.

    `score` is the objective because neither of the other two can tell a good
    read from a bad one on its own: a pass that returns nonsense puts a box on
    every line (low `unread`) and a pass that drops one short heading still
    covers most of the ink (high `coverage`). Letters weighted by confidence
    falls only when the recogniser is actually unsure.
    """

    unread: float
    coverage: float
    score: float
    layout: object
    image: object
    psm: int
    recovery: str | None = None

    def beats(self, other: "_Pass") -> bool:
        return self.score > other.score * (1 + SCORE_MARGIN)


@dataclass(frozen=True)
class _LineRead:
    """The result of reading one line crop."""

    text: str
    confidence: float
    score: float
    words: list[tuple[str, int, int, int, int]]


def _read_line(crop, languages: list[str], oem: int) -> _LineRead:
    """Read one line crop, keeping the mode that reads the most confident letters.

    Both single-line modes are tried because they fail differently: 7 assumes one
    uniform line, 8 treats the crop as a single word. The raw crop and a
    thickened copy are both read because a thin-stroked line that the page-level
    pass could not see is often only legible once its strokes are filled in.

    A reading below LINE_CONFIDENCE is discarded. Measured on a noisy scan, the
    lines the page pass legitimately dropped come back at 0.94-0.95 confidence,
    while noise specks read as junk at 0.27-0.40, so the floor separates them.
    Without it the recovery invents lines on a degraded page, which is worse
    than the omission it is meant to fix.
    """
    best = _LineRead("", 0.0, 0.0, [])
    for variant in ("raw", "thicken"):
        image = crop if variant == "raw" else preprocess.thicken(crop)
        for psm in _LINE_PSM:
            page = layout.build_layout(
                engine.image_to_tsv(image, languages, psm, oem),
                1,
                image.width,
                image.height,
                True,
            )
            text = page.text.strip()
            if not text or page.mean_confidence < LINE_CONFIDENCE:
                continue
            letters = sum(1 for char in text if char.isalpha())
            score = letters * page.mean_confidence
            if score > best.score * (1 + SCORE_MARGIN):
                best = _LineRead(
                    text=text,
                    confidence=page.mean_confidence,
                    score=score,
                    words=[
                        (word.text, word.bbox.x, word.bbox.y, word.bbox.width, word.bbox.height)
                        for line in page.lines
                        for word in line.words
                    ],
                )
    return best


def _read_dropped_lines(
    image,
    page_layout,
    bands: list[list[int]],
    languages: list[str],
    oem: int,
    rtl: bool,
):
    """Re-read lines the page-level pass returned nothing for.

    Page-level segmentation decides what counts as a line before it reads it,
    and a short line — a case number, a heading, a line carrying diacritics —
    can be classified as noise and dropped whole. The same crop read as a single
    line with no layout analysis usually comes back, so it is the layout
    analyser, not the recogniser, that discarded it.

    Only lines with no recognised word are touched, so a line the page pass did
    read is never replaced by a line-level reading. Returns the layout with the
    recovered lines added, and how many were recovered.
    """
    from ocr_engine.schemas.ocr import BoundingBox, Line, Word

    word_rows = [
        (word.bbox.y, word.bbox.y + word.bbox.height)
        for line in page_layout.lines
        for word in line.words
    ]
    dropped = [
        (top, bottom)
        for top, bottom in bands
        if not any(w_top < bottom and w_bottom > top for w_top, w_bottom in word_rows)
    ]
    if not dropped:
        return page_layout, 0

    recovered: list[Line] = []
    for top, bottom in dropped:
        # Keep the diacritics above and the descenders below inside the crop.
        pad = max(4, (bottom - top) // 4)
        crop_top = max(0, top - pad)
        crop = image.crop((0, crop_top, image.width, min(image.height, bottom + pad)))
        read = _read_line(crop, languages, oem)
        if not read.text:
            continue
        lefts = [word[1] for word in read.words]
        rights = [word[1] + word[3] for word in read.words]
        recovered.append(
            Line(
                line_number=0,
                text=read.text,
                rtl=rtl,
                bbox=BoundingBox(
                    x=min(lefts, default=0),
                    y=top,
                    width=max(rights, default=image.width) - min(lefts, default=0),
                    height=max(1, bottom - top),
                ),
                words=[
                    Word(
                        text=text,
                        bbox=BoundingBox(
                            x=left, y=crop_top + word_top, width=width, height=height
                        ),
                        confidence=read.confidence,
                    )
                    for text, left, word_top, width, height in read.words
                ],
            )
        )

    if not recovered:
        return page_layout, 0

    merged = _insert_by_row(page_layout.lines, recovered)
    merged = [line.model_copy(update={"line_number": index}) for index, line in enumerate(merged)]
    return (
        page_layout.model_copy(update={"lines": merged, "text": "\n".join(l.text for l in merged)}),
        len(recovered),
    )


def _insert_by_row(existing, recovered):
    """Merge recovered lines into the page order without reordering the page.

    `build_layout` already decided the reading order, including which column is
    read first. Sorting the merged list by y would undo that and put a recovered
    line between two lines of a different column, so a recovered line is placed
    after the last existing line whose top is above it. That keeps every
    original relative order intact.
    """
    merged = list(existing)
    for line in recovered:
        position = 0
        for index, current in enumerate(merged):
            if current.bbox.y <= line.bbox.y:
                position = index + 1
        merged.insert(position, line)
    return merged


def _read_page(image, page_number: int, languages: list[str], psm: int, oem: int, rtl: bool) -> _Pass:
    tsv = engine.image_to_tsv(image, languages, psm, oem)
    page_layout = layout.build_layout(
        tsv,
        page_number=page_number,
        page_width=image.width,
        page_height=image.height,
        rtl=rtl,
    )
    return _Pass(
        unread=_unread_rows(image, page_layout),
        coverage=_ink_coverage(image, page_layout),
        score=_letter_count(page_layout.text) * page_layout.mean_confidence,
        layout=page_layout,
        image=image,
        psm=psm,
    )


def _ocr_page(
    image,
    page_number: int,
    languages: list[str],
    options: ProcessingOptions,
    rtl: bool,
) -> PageResult:
    settings = get_settings()
    psm = options.psm if options.psm is not None else settings.ocr_psm

    prepared = preprocess.prepare(
        image,
        detect_orientation_degrees=options.detect_orientation,
        deskew_page=options.deskew,
        denoise_page=options.denoise,
        threshold_page=options.threshold,
        languages=languages,
    )

    current = _read_page(prepared, page_number, languages, psm, settings.ocr_oem, rtl)
    first_coverage = current.coverage

    if current.coverage < MIN_COVERAGE or current.unread > MAX_UNREAD_ROWS:
        # Ink with no word on it means a line was dropped or a stroke was too
        # thin to classify. Both faults look like success from the inside: the
        # words that did come back are genuine and confident. Neither is
        # fixable by asking the same question twice, so try the two levers that
        # change the question — page segmentation and stroke weight — and keep
        # the pass that leaves the fewest lines unread.
        for variant, variant_image in (
            ("segmentation", current.image),
            ("thicken", preprocess.thicken(current.image)),
        ):
            for candidate_psm in _ALTERNATIVE_PSM:
                if variant == "segmentation" and candidate_psm == current.psm:
                    continue
                candidate = _read_page(
                    variant_image, page_number, languages, candidate_psm, settings.ocr_oem, rtl
                )
                if candidate.beats(current):
                    current = replace(candidate, recovery=variant)
    prepared, page_layout = current.image, current.layout
    recovery_used = current.recovery

    # A line can survive every page-level pass with no words on it, because the
    # layout analysis discarded it before recognition. Read those lines on their
    # own; the crop has no layout to analyse, so the fault cannot recur.
    bands = _text_bands(prepared)
    page_layout, recovered_lines = _read_dropped_lines(
        prepared, page_layout, bands, languages, settings.ocr_oem, rtl
    )

    detected: list[Table] = []
    if options.tables:
        detected = tables.detect(prepared, page_layout, rtl=rtl)

    text = page_layout.text
    result = PageResult(
        page_number=page_number,
        text=text,
        normalized_text=normalize.normalize_for_search(text),
        method="ocr" if text.strip() else "unreadable",
        mean_confidence=page_layout.mean_confidence,
        width=prepared.width,
        height=prepared.height,
        lines=page_layout.lines,
        tables=detected,
    )
    if recovery_used == "thicken":
        result.warnings.append(
            f"page {page_number}: the first pass left {1 - first_coverage:.0%} of the page ink "
            "unread, so the strokes were thickened and the page read again; "
            "check the result against the original."
        )
    elif recovery_used == "segmentation":
        result.warnings.append(
            f"page {page_number}: the first pass left {1 - first_coverage:.0%} of the page ink "
            "unread, so another page segmentation was used; "
            "check the result against the original."
        )
    if recovered_lines:
        result.warnings.append(
            f"page {page_number}: {recovered_lines} line(s) were dropped by the page "
            "layout analysis and read separately; verify them against the original."
        )
    if not text.strip():
        result.warnings.append(
            f"page {page_number}: nothing was recognised; the page may be blank, "
            "rotated, or too degraded to read."
        )
    elif page_layout.mean_confidence < 0.6:
        result.warnings.append(
            f"page {page_number}: low mean confidence "
            f"({page_layout.mean_confidence:.2f}); verify against the original."
        )
    return result


def _image_from_upload(upload: ValidatedUpload):
    import io

    from PIL import Image

    image = Image.open(io.BytesIO(upload.data))
    # A palette or CMYK image must be flattened before binarisation.
    if image.mode not in ("L", "RGB"):
        image = image.convert("RGB")
    image.load()
    return image


def process_upload(
    upload: ValidatedUpload,
    languages: list[str],
    options: ProcessingOptions,
) -> tuple[list[PageResult], list[str]]:
    """Return per-page results and document-level warnings."""
    settings = get_settings()
    rtl = layout.is_rtl(languages)
    warnings: list[str] = []

    if upload.kind is not FileKind.PDF:
        page = _ocr_page(_image_from_upload(upload), 1, languages, options, rtl)
        return [page], warnings

    return _process_pdf(upload, languages, options, rtl, warnings)


def _process_pdf(
    upload: ValidatedUpload,
    languages: list[str],
    options: ProcessingOptions,
    rtl: bool,
    warnings: list[str],
) -> tuple[list[PageResult], list[str]]:
    import pymupdf

    settings = get_settings()
    dpi = options.dpi or settings.ocr_dpi
    pages: list[PageResult] = []

    try:
        document = pymupdf.open(stream=upload.data, filetype="pdf")
    except Exception as exc:
        raise ExtractionFailed("pdf_unreadable", "The PDF could not be opened.") from exc

    try:
        if document.page_count > settings.max_pages:
            raise ExtractionFailed(
                "too_many_pages",
                f"The PDF has {document.page_count} pages; the limit is {settings.max_pages}.",
            )

        for index in range(document.page_count):
            page_number = index + 1
            try:
                page = document.load_page(index)
            except Exception as exc:
                pages.append(
                    PageResult(
                        page_number=page_number,
                        text="",
                        method="unreadable",
                        warnings=[f"page {page_number}: the page object is damaged ({exc.__class__.__name__})."],
                    )
                )
                continue

            embedded = ""
            try:
                embedded = page.get_text("text") or ""
            except Exception:
                embedded = ""

            if _usable_text_layer(embedded):
                text = embedded.strip()
                pages.append(
                    PageResult(
                        page_number=page_number,
                        text=text,
                        normalized_text=normalize.normalize_for_search(text),
                        method="text_layer",
                        mean_confidence=1.0,
                        width=int(page.rect.width),
                        height=int(page.rect.height),
                    )
                )
                continue

            try:
                pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
                from PIL import Image

                image = Image.frombytes(
                    "L", (pixmap.width, pixmap.height), pixmap.samples
                )
                pages.append(_ocr_page(image, page_number, languages, options, rtl))
            except Exception as exc:
                logger.warning("page OCR failed page=%s error=%s", page_number, exc.__class__.__name__)
                pages.append(
                    PageResult(
                        page_number=page_number,
                        text="",
                        method="unreadable",
                        warnings=[
                            f"page {page_number}: could not be rendered for OCR "
                            f"({exc.__class__.__name__})."
                        ],
                    )
                )
    finally:
        document.close()

    return pages, warnings


def build_artifacts(
    upload: ValidatedUpload,
    languages: list[str],
    options: ProcessingOptions,
    pages: list[PageResult],
) -> dict[str, bytes]:
    """Render the requested artifacts. Called only when the caller asked."""
    settings = get_settings()
    outputs: dict[str, bytes] = {}
    if not (options.return_hocr or options.return_searchable_pdf):
        return outputs

    psm = options.psm if options.psm is not None else settings.ocr_psm
    rtl = layout.is_rtl(languages)
    images = _artifact_images(upload, options)

    hocr_parts: list[str] = []
    pdf_parts: list[bytes] = []
    for index, image in enumerate(images):
        prepared = preprocess.prepare(
            image,
            detect_orientation_degrees=options.detect_orientation,
            deskew_page=options.deskew,
            denoise_page=options.denoise,
            threshold_page=options.threshold,
            languages=languages,
        )
        if options.return_hocr:
            hocr_parts.append(engine.image_to_hocr(prepared, languages, psm, settings.ocr_oem))
        if options.return_searchable_pdf:
            pdf_parts.append(
                engine.image_to_searchable_pdf(prepared, languages, psm, settings.ocr_oem)
            )

    if options.return_hocr and hocr_parts:
        outputs["hocr"] = _merge_hocr(hocr_parts).encode("utf-8")
    if options.return_searchable_pdf and pdf_parts:
        outputs["pdf"] = _merge_pdfs(pdf_parts)
    return outputs


def _artifact_images(upload: ValidatedUpload, options: ProcessingOptions) -> list:
    if upload.kind is not FileKind.PDF:
        return [_image_from_upload(upload)]

    import pymupdf
    from PIL import Image

    dpi = options.dpi or get_settings().ocr_dpi
    images = []
    document = pymupdf.open(stream=upload.data, filetype="pdf")
    try:
        for index in range(document.page_count):
            pixmap = document.load_page(index).get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
            images.append(Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples))
    finally:
        document.close()
    return images


def _merge_hocr(parts: list[str]) -> str:
    bodies = []
    for part in parts:
        start = part.find("<body")
        end = part.rfind("</body>")
        bodies.append(part[start:end] if start >= 0 and end > start else part)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
        '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">\n'
        "<html xmlns='http://www.w3.org/1999/xhtml' xml:lang='ar' lang='ar'>\n"
        + "\n".join(bodies)
        + "\n</html>\n"
    )


def _merge_pdfs(parts: list[bytes]) -> bytes:
    import pymupdf

    merged = pymupdf.open()
    try:
        for part in parts:
            with pymupdf.open(stream=part, filetype="pdf") as page_doc:
                merged.insert_pdf(page_doc)
        return merged.tobytes()
    finally:
        merged.close()


def process_with_timing(upload, languages, options):
    started = time.perf_counter()
    pages, warnings = process_upload(upload, languages, options)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return pages, warnings, elapsed_ms
