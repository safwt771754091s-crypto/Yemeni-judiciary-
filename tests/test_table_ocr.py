"""Unit tests for the opt-in table-rule image preprocessor."""
from __future__ import annotations

from PIL import Image, ImageDraw

from app.services.table_ocr import remove_table_rules


def _table_page() -> Image.Image:
    image = Image.new("RGB", (640, 420), "white")
    draw = ImageDraw.Draw(image)
    for y in (70, 190, 310):
        draw.line((45, y, 595, y), fill="black", width=2)
    for x in (45, 320, 595):
        draw.line((x, 70, x, 310), fill="black", width=2)
    # Short text-like strokes should not be mistaken for full-width rules.
    for y in (105, 130, 225, 250):
        draw.rectangle((85, y, 220, y + 3), fill="black")
        draw.rectangle((355, y, 510, y + 3), fill="black")
    return image


def test_rule_removal_uses_a_copy_and_preserves_original():
    original = _table_page()
    before = original.copy()

    cleaned, metadata = remove_table_rules(original)

    assert metadata["applied"] is True
    assert metadata["horizontal_rules"] >= 2
    assert metadata["vertical_rules"] >= 2
    assert metadata["removed_pixels"] > 0
    assert original.tobytes() == before.tobytes()
    assert cleaned.tobytes() != original.tobytes()


def test_plain_text_page_is_left_unchanged():
    image = Image.new("RGB", (640, 420), "white")
    draw = ImageDraw.Draw(image)
    for y in (90, 130, 170, 210):
        draw.rectangle((80, y, 250, y + 3), fill="black")

    cleaned, metadata = remove_table_rules(image)

    assert metadata["applied"] is False
    assert cleaned.tobytes() == image.tobytes()
    assert image.getpixel((100, 91)) == (0, 0, 0)


def test_small_images_are_not_processed():
    image = Image.new("RGB", (32, 32), "white")

    cleaned, metadata = remove_table_rules(image)

    assert metadata["applied"] is False
    assert metadata["reason"] == "image_too_small"
    assert cleaned.size == image.size

[executed on device: localhost (92dad667-c9b2-4601-b71d-68120924cb5a)]