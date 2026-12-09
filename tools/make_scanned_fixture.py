"""Build a real scanned-style PDF: shaped Arabic rendered to pixels, no text layer.

This is the fixture the OCR path exists for. Two details make it honest:

* The page is rendered with Pillow's raqm layout engine, which performs Arabic
  joining and bidi reordering. Drawing Arabic without shaping produces
  disconnected letters in visual order, and OCR then "fails" on text that was
  never rendered correctly in the first place - the fixture, not the reader,
  would be the bug.
* The raster is embedded in a PDF that carries no text operators, so anything
  recovered can only have come from OCR.
"""
from __future__ import annotations

import io
import sys

import pymupdf
from PIL import Image, ImageDraw, ImageFont

FONT_PATH = "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf"
WIDTH, HEIGHT, DPI = 1240, 1754, 150  # A4 at 150 dpi

LINES = [
    "المحكمة الابتدائية التجارية بأمانة العاصمة",
    "الدعوى رقم 001/2026",
    "المدعي: شركة النور لتجارة مواد البناء",
    "المدعى عليه: مؤسسة البناء الحديث للمقاولات",
    "الموضوع: مطالبة بمبلغ مالي ناشئة عن عقد توريد مواد بناء",
    "",
    "الوقائع:",
    "أبرم الطرفان عقد توريد مواد بناء بقيمة 12,000,000 ريال،",
    "وسلم المدعي المواد بموجب محاضر استلام، ولم يسدد المدعى عليه",
    "المتبقي وقدره 9,000,000 ريال.",
    "",
    "الطلبات:",
    "1. إلزام المدعى عليه بدفع مبلغ 9,000,000 ريال.",
    "2. إلزام المدعى عليه بالرسوم والمصاريف.",
    "",
    "الدفوع:",
    "1. يدعي المدعى عليه أنه سدد مبلغا إضافيا نقدا.",
]


def render_page() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(FONT_PATH, 30)
    margin = 120
    y = 160
    for line in LINES:
        if line:
            # direction/language let raqm join the letters and order the run.
            draw.text(
                (WIDTH - margin, y),
                line,
                font=font,
                fill="black",
                anchor="ra",
                direction="rtl",
                language="ar",
            )
        y += 58
    return image


def build_scanned_pdf(path: str) -> None:
    image = render_page()
    out = pymupdf.open()
    page = out.new_page(width=595, height=842)
    # This Pillow build has no PNG encoder; JPEG is fine for a scan and keeps
    # the fixture dependency-free. Inserting the raster (not text) is what makes
    # it a scan.
    page.insert_image(page.rect, stream=_as_jpeg(image))
    out.save(path)
    out.close()


def _as_jpeg(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=92)
    return buffer.getvalue()


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "/tmp/scanned_case.pdf"
    build_scanned_pdf(target)
    with pymupdf.open(target) as doc:
        text = doc[0].get_text("text")
        print(f"written: {target}")
        print(f"text layer chars: {len(text.strip())}  <- must be 0 for a true scan")

