"""Table detection from ruling lines.

Judicial filings use ruled tables for fees, dates and case schedules. Detection
works on the ruling lines themselves rather than on text clustering, because a
table's defining property is its grid.

Cell text is taken from the words the OCR already produced, assigned by
containment. Cells are reported only when the grid is real; a page without
ruled lines returns no tables rather than a guess.
"""

from __future__ import annotations

import numpy as np

from ocr_engine.schemas.ocr import BoundingBox, Table, TableCell

MIN_CELL_PX = 12
MAX_TABLES = 10


def _grid_lines(binary: np.ndarray):
    import cv2

    height, width = binary.shape[:2]
    horizontal_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(20, width // 30), 1)
    )
    vertical_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (1, max(20, height // 30))
    )
    inverted = cv2.bitwise_not(binary)
    horizontal = cv2.morphologyEx(inverted, cv2.MORPH_OPEN, horizontal_kernel)
    vertical = cv2.morphologyEx(inverted, cv2.MORPH_OPEN, vertical_kernel)
    return horizontal, vertical


def _cluster_positions(values: list[int], tolerance: int = 8) -> list[int]:
    if not values:
        return []
    values = sorted(values)
    clusters = [[values[0]]]
    for value in values[1:]:
        if value - clusters[-1][-1] <= tolerance:
            clusters[-1].append(value)
        else:
            clusters.append([value])
    return [int(sum(c) / len(c)) for c in clusters]


def detect(image, page_layout, rtl: bool = True) -> list[Table]:
    import cv2

    array = np.array(image.convert("L"))
    if array.size == 0:
        return []

    _, binary = cv2.threshold(array, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    horizontal, vertical = _grid_lines(binary)

    grid = cv2.add(horizontal, vertical)
    contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    found: list[Table] = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < MIN_CELL_PX * 3 or h < MIN_CELL_PX * 2:
            continue

        region_h = horizontal[y : y + h, x : x + w]
        region_v = vertical[y : y + h, x : x + w]

        row_lines = _cluster_positions(
            [y + row for row in np.where(region_h.sum(axis=1) > w * 0.3)[0]]
        )
        col_lines = _cluster_positions(
            [x + col for col in np.where(region_v.sum(axis=0) > h * 0.3)[0]]
        )

        rows = len(row_lines) - 1
        columns = len(col_lines) - 1
        if rows < 1 or columns < 1:
            continue

        cells: list[TableCell] = []
        for row_index in range(rows):
            for col_index in range(columns):
                cell_x = col_lines[col_index]
                cell_y = row_lines[row_index]
                cell_w = col_lines[col_index + 1] - cell_x
                cell_h = row_lines[row_index + 1] - cell_y
                if cell_w < MIN_CELL_PX or cell_h < MIN_CELL_PX:
                    continue
                cells.append(
                    TableCell(
                        row=row_index,
                        column=col_index,
                        bbox=BoundingBox(x=cell_x, y=cell_y, width=cell_w, height=cell_h),
                        text=_cell_text(page_layout, cell_x, cell_y, cell_w, cell_h, rtl),
                    )
                )

        found.append(
            Table(
                bbox=BoundingBox(x=x, y=y, width=w, height=h),
                rows=rows,
                columns=columns,
                cells=cells,
            )
        )
        if len(found) >= MAX_TABLES:
            break

    return found


def _cell_text(page_layout, x: int, y: int, w: int, h: int, rtl: bool) -> str:
    """Collect the words whose centre falls inside the cell.

    Reading order inside a cell follows the page direction so an Arabic cell
    reads right to left.
    """
    inside = []
    for line in page_layout.lines:
        for word in line.words:
            cx = word.bbox.x + word.bbox.width / 2
            cy = word.bbox.y + word.bbox.height / 2
            if x <= cx <= x + w and y <= cy <= y + h:
                inside.append(word)
    inside.sort(key=lambda word: (word.bbox.y, -word.bbox.x if rtl else word.bbox.x))
    return " ".join(word.text for word in inside)
