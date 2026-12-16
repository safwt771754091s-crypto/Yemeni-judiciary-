"""Conservative, opt-in table-rule isolation for OCR experiments.

This module never mutates the source image and is deliberately not wired into
the production OCR path until it has been validated on de-identified real
Yemeni court documents. It removes only long, thin, high-contrast rules from a
copy; callers must retain the original image and its OCR result.
"""
from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Return half-open intervals of consecutive true values."""
    padded = np.concatenate(([False], mask, [False]))
    changes = np.flatnonzero(padded[1:] != padded[:-1])
    return [(int(start), int(end)) for start, end in zip(changes[::2], changes[1::2], strict=False)]


def _rule_groups(
    ink: np.ndarray, *, axis: int, min_fraction: float, max_thickness: int
) -> list[tuple[int, int]]:
    """Find thin rows/columns containing a long continuous dark run."""
    height, width = ink.shape
    scan_length = width if axis == 0 else height
    scan_count = height if axis == 0 else width
    minimum_run = max(24, int(scan_length * min_fraction))
    candidates = np.zeros(scan_count, dtype=bool)

    for index in range(scan_count):
        line = ink[index, :] if axis == 0 else ink[:, index]
        candidates[index] = any(
            end - start >= minimum_run for start, end in _runs(line)
        )

    groups = _runs(candidates)
    return [
        (start, end)
        for start, end in groups
        if 1 <= end - start <= max_thickness
    ]


def remove_table_rules(
    image: Image.Image,
    *,
    threshold: int = 175,
    min_line_fraction: float = 0.35,
    max_thickness: int = 4,
) -> tuple[Image.Image, dict[str, Any]]:
    """Return a line-reduced image copy and auditable detection metadata.

    A page is left unchanged unless at least two horizontal or vertical rules
    are detected. The source image is never modified. This is an experimental
    preprocessor, not a replacement for full-page OCR.
    """
    if image.width < 48 or image.height < 48:
        return image.copy(), {
            "applied": False,
            "reason": "image_too_small",
            "horizontal_rules": 0,
            "vertical_rules": 0,
            "removed_pixels": 0,
        }

    gray = np.asarray(image.convert("L"))
    ink = gray < threshold
    horizontal = _rule_groups(
        ink, axis=0, min_fraction=min_line_fraction, max_thickness=max_thickness
    )
    vertical = _rule_groups(
        ink, axis=1, min_fraction=min_line_fraction, max_thickness=max_thickness
    )

    if len(horizontal) + len(vertical) < 2:
        return image.copy(), {
            "applied": False,
            "reason": "insufficient_rule_evidence",
            "horizontal_rules": len(horizontal),
            "vertical_rules": len(vertical),
            "removed_pixels": 0,
        }

    rule_mask = np.zeros_like(ink, dtype=bool)
    for start, end in horizontal:
        rule_mask[start:end, :] |= ink[start:end, :]
    for start, end in vertical:
        rule_mask[:, start:end] |= ink[:, start:end]

    cleaned = np.asarray(image.convert("RGB")).copy()
    cleaned[rule_mask] = 255
    result = Image.fromarray(cleaned, mode="RGB")
    return result, {
        "applied": True,
        "reason": "thin_long_rules_detected",
        "horizontal_rules": len(horizontal),
        "vertical_rules": len(vertical),
        "removed_pixels": int(rule_mask.sum()),
    }

[executed on device: localhost (92dad667-c9b2-4601-b71d-68120924cb5a)]