"""Rebuild reading order from Tesseract's word boxes.

Tesseract returns words with coordinates but in its own emission order, and for
Arabic that order is frequently wrong: it emits right-to-left runs left-to-right
within a line, and multi-column pages come back interleaved by vertical position
rather than by column. Naively joining the words therefore produces lines that
read backwards and columns that alternate.

The fix is to stop trusting the emission order and rebuild from geometry:

1. Group words into lines by their vertical centre, not by Tesseract's block
   and paragraph numbers, which split and merge unpredictably on scans.
2. Order the words inside a line by x, descending for Arabic.
3. Group lines into columns by detecting a vertical gutter, then order the
   columns right-to-left for Arabic and left-to-right otherwise.

Nothing here rewrites a word. Text is the exact characters Tesseract produced;
only the order in which words are joined is decided.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from ocr_engine.schemas.ocr import BoundingBox, Line, PageLayout, Word

# A line is a run of words whose vertical centres overlap this much of the
# shorter word's height. Above 0.6 a superscript and its base word stay
# together; below it, a tight paragraph starts merging separate lines.
LINE_OVERLAP = 0.6

# Two columns are recognised when the gap between them is at least this
# fraction of the page width. Below that the page is a single column with wide
# word spacing.
COLUMN_GUTTER_RATIO = 0.06

# Every column must hold at least this many lines. A bilingual header splits
# into two "columns" of one or two lines each; a real court form has a body in
# each column.
MIN_COLUMN_LINES = 3


@dataclass
class _RawWord:
    text: str
    left: int
    top: int
    width: int
    height: int
    conf: float
    block: int
    par: int
    line: int


@dataclass
class _Line:
    words: list[_RawWord] = field(default_factory=list)

    @property
    def top(self) -> int:
        return min(w.top for w in self.words)

    @property
    def bottom(self) -> int:
        return max(w.top + w.height for w in self.words)

    @property
    def centre(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def height(self) -> int:
        return max(1, self.bottom - self.top)


def _parse_tsv(tsv: str) -> list[_RawWord]:
    words: list[_RawWord] = []
    if not tsv:
        return words

    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in reader:
        try:
            text = (row.get("text") or "").strip()
            if not text:
                continue
            conf_raw = row.get("conf") or "-1"
            conf = float(conf_raw)
            if conf < 0:
                # -1 marks a structural row, not a recognised word.
                continue
            left = int(row.get("left") or 0)
            top = int(row.get("top") or 0)
            width = int(row.get("width") or 0)
            height = int(row.get("height") or 0)
        except (TypeError, ValueError):
            continue

        if width <= 0 or height <= 0:
            continue

        words.append(
            _RawWord(
                text=text,
                left=left,
                top=top,
                width=width,
                height=height,
                conf=conf,
                block=int(row.get("block_num") or 0),
                par=int(row.get("par_num") or 0),
                line=int(row.get("line_num") or 0),
            )
        )
    return words


def _vertical_overlap(a_top: int, a_bottom: int, b_top: int, b_bottom: int) -> float:
    overlap = min(a_bottom, b_bottom) - max(a_top, b_top)
    if overlap <= 0:
        return 0.0
    shorter = min(a_bottom - a_top, b_bottom - b_top)
    return overlap / shorter if shorter > 0 else 0.0


def _group_lines(words: list[_RawWord]) -> list[_Line]:
    """Cluster words into lines using vertical overlap, not Tesseract's numbering."""
    lines: list[_Line] = []
    for word in sorted(words, key=lambda w: (w.top, w.left)):
        placed = False
        for line in lines:
            if _vertical_overlap(
                word.top, word.top + word.height, line.top, line.bottom
            ) >= LINE_OVERLAP:
                line.words.append(word)
                placed = True
                break
        if not placed:
            lines.append(_Line(words=[word]))

    for line in lines:
        line.words.sort(key=lambda w: w.left)
    lines.sort(key=lambda ln: (ln.top, min(w.left for w in ln.words)))
    return lines


def _detect_columns(lines: list[_Line], page_width: int) -> list[list[_Line]]:
    """Split lines into columns when a consistent vertical gutter exists."""
    if len(lines) < 4 or page_width <= 0:
        return [lines]

    # Count how many lines have ink in each horizontal band.
    bands = 100
    occupancy = [0] * bands
    for line in lines:
        seen: set[int] = set()
        for word in line.words:
            start = int(word.left / page_width * bands)
            end = int((word.left + word.width) / page_width * bands)
            for band in range(max(0, start), min(bands, end + 1)):
                seen.add(band)
        for band in seen:
            occupancy[band] += 1

    threshold = max(1, int(len(lines) * 0.15))
    gutters: list[tuple[int, int]] = []
    run_start: int | None = None
    for band, count in enumerate(occupancy):
        if count <= threshold:
            if run_start is None:
                run_start = band
        elif run_start is not None:
            gutters.append((run_start, band - 1))
            run_start = None
    if run_start is not None:
        gutters.append((run_start, bands - 1))

    min_width = int(COLUMN_GUTTER_RATIO * bands)
    real = [
        (a, b)
        for a, b in gutters
        if (b - a + 1) >= min_width and a > 0 and b < bands - 1
    ]
    if not real:
        return [lines]

    # Assign each line to a column by the mean x of its words.
    cut_points = [(a + b) / 2 / bands * page_width for a, b in real]
    columns: dict[int, list[_Line]] = {}
    for line in lines:
        mean_x = sum(w.left + w.width / 2 for w in line.words) / len(line.words)
        index = sum(1 for cut in cut_points if mean_x > cut)
        columns.setdefault(index, []).append(line)

    if len(columns) < 2:
        return [lines]

    # A bilingual page — an Arabic line on the right, its English translation on
    # the left, alternating — leaves a gutter between the scripts that looks
    # like a column break. Splitting it reads every Arabic line above every
    # English line, which is not the order on the paper. Such a page has only a
    # line or two on each side, so requiring several lines per column keeps the
    # split for a body of text and drops it for a header. Note that lines at the
    # same height are already merged into one line by _group_lines, so this
    # gutter can only appear on a page whose left and right sides interleave.
    columns = list(columns.values())
    if min(len(column) for column in columns) < MIN_COLUMN_LINES:
        return [lines]
    return columns


_ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
_LATIN = re.compile(r"[A-Za-z]")


def _line_direction(words: list["_RawWord"], page_rtl: bool) -> bool:
    """Decide the reading direction of a single line.

    A page is not uniformly directional. A Yemeni filing routinely has an
    English heading, a Latin case number, or a supplier name in capitals on an
    otherwise Arabic page. Ordering those words right-to-left reverses them, and
    a reversed case number is a wrong case number.

    The line's own script wins; the page direction is the tie-break when a line
    holds no letters of either script (digits and punctuation only).
    """
    arabic = sum(len(_ARABIC.findall(word.text)) for word in words)
    latin = sum(len(_LATIN.findall(word.text)) for word in words)
    if arabic == latin:
        return page_rtl
    return arabic > latin


def _clean_word(text: str) -> str:
    """Strip the direction marks Tesseract wraps around recognised words.

    The engine marks word boundaries with U+200E and U+200F. They carry no
    content, and left in place they appear as stray marks in a judgment and
    break exact-match search, so they are removed here rather than at display
    time: every consumer of the text needs them gone.
    """
    return text.replace("\u200e", "").replace("\u200f", "").strip()


def build_layout(
    tsv: str,
    page_number: int,
    page_width: int,
    page_height: int,
    rtl: bool,
) -> PageLayout:
    """Turn raw TSV into ordered lines and words.

    `rtl` selects the horizontal direction: Arabic pages are read right to
    left, so words are ordered by descending x and columns from the right.
    """
    raw_words = _parse_tsv(tsv)
    if not raw_words:
        return PageLayout(
            page_number=page_number,
            width=page_width,
            height=page_height,
            lines=[],
            text="",
            mean_confidence=0.0,
        )

    lines = _group_lines(raw_words)
    columns = _detect_columns(lines, page_width)

    if rtl:
        # The rightmost column is read first on an Arabic page.
        columns = list(reversed(columns))

    ordered_lines: list[Line] = []
    line_index = 0
    for column in columns:
        for line in column:
            line_rtl = _line_direction(line.words, rtl)
            words = sorted(line.words, key=lambda w: w.left, reverse=line_rtl)
            ordered_words = [
                Word(
                    text=_clean_word(w.text),
                    bbox=BoundingBox(x=w.left, y=w.top, width=w.width, height=w.height),
                    confidence=round(w.conf / 100.0, 4),
                )
                for w in words
                if _clean_word(w.text)
            ]
            # Join with a space. Arabic words are separated by spaces in print,
            # and a missing space would merge two words into a non-word.
            text = " ".join(w.text for w in ordered_words)
            ordered_lines.append(
                Line(
                    line_number=line_index,
                    text=text,
                    rtl=line_rtl,
                    bbox=BoundingBox(
                        x=min(w.left for w in line.words),
                        y=line.top,
                        width=max(w.left + w.width for w in line.words)
                        - min(w.left for w in line.words),
                        height=line.height,
                    ),
                    words=ordered_words,
                )
            )
            line_index += 1

    page_text = "\n".join(ln.text for ln in ordered_lines)
    confidences = [w.conf for w in raw_words]
    mean_conf = round(sum(confidences) / len(confidences) / 100.0, 4) if confidences else 0.0

    return PageLayout(
        page_number=page_number,
        width=page_width,
        height=page_height,
        lines=ordered_lines,
        text=page_text,
        mean_confidence=mean_conf,
        column_count=len(columns),
    )


def is_rtl(languages: list[str]) -> bool:
    """Arabic and Hebrew script read right to left."""
    rtl_langs = {"ara", "heb", "fas", "urd", "syr"}
    return any(lang.split("_")[0] in rtl_langs for lang in languages)
