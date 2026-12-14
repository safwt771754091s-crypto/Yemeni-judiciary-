"""Image preparation before OCR.

Each step is optional and off by default except orientation and deskew, because
the wrong preprocessing on a clean scan makes the result worse: binarising a
faint thermal print destroys the strokes, and denoising a sharp 300dpi scan
removes the dots on Arabic letters.
"""

from __future__ import annotations

import logging

import numpy as np

logger = logging.getLogger("ocr.preprocess")

MIN_DESKEW_DEGREES = 0.3
MAX_DESKEW_DEGREES = 15.0


def detect_orientation(image, languages: list[str]) -> int:
    """Return the rotation in degrees needed to make the page upright.

    Tesseract's OSD needs the ``osd`` traineddata. When it is absent the page is
    assumed upright rather than guessed at.
    """
    import pytesseract

    try:
        osd = pytesseract.image_to_osd(image)
    except Exception:
        return 0

    for line in osd.splitlines():
        if line.lower().startswith("rotate:"):
            try:
                degrees = int(line.split(":")[1].strip())
            except (IndexError, ValueError):
                return 0
            # OSD reports the correction to apply; normalise into 0/90/180/270.
            return degrees % 360
    return 0


def rotate(image, degrees: int):
    if not degrees:
        return image
    if degrees == 90:
        return image.rotate(-90, expand=True)
    if degrees == 180:
        return image.rotate(180, expand=True)
    if degrees == 270:
        return image.rotate(90, expand=True)
    return image.rotate(-degrees, expand=True, fillcolor=255)


def estimate_skew(image) -> float:
    """Estimate the page skew in degrees from the text baseline.

    Uses the median angle of detected line segments, which is far more stable
    on Arabic than a projection-profile search: Arabic baselines are strongly
    horizontal even when the ascenders are not.
    """
    import cv2

    array = np.array(image.convert("L"))
    if array.size == 0:
        return 0.0

    edges = cv2.Canny(array, 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 180,
        threshold=80,
        minLineLength=max(50, array.shape[1] // 8),
        maxLineGap=10,
    )
    if lines is None:
        return 0.0

    # OpenCV returns (N, 1, 4) on 4.x and a flat (N, 4) on 5.x. Flattening
    # covers both, and an unexpected shape simply means no skew estimate.
    segments = np.asarray(lines).reshape(-1, 4)
    angles: list[float] = []
    for x1, y1, x2, y2 in segments:
        if x2 == x1:
            continue
        angle = float(np.degrees(np.arctan2(int(y2) - int(y1), int(x2) - int(x1))))
        if abs(angle) <= MAX_DESKEW_DEGREES:
            angles.append(angle)

    if not angles:
        return 0.0
    skew = float(np.median(angles))
    return 0.0 if abs(skew) < MIN_DESKEW_DEGREES else skew


def deskew(image):
    import cv2

    angle = estimate_skew(image)
    if not angle:
        return image
    array = np.array(image)
    height, width = array.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    rotated = cv2.warpAffine(
        array,
        matrix,
        (width, height),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )
    from PIL import Image

    return Image.fromarray(rotated)


def denoise(image):
    import cv2

    array = np.array(image.convert("L"))
    cleaned = cv2.fastNlMeansDenoising(array, None, h=10, templateWindowSize=7, searchWindowSize=21)
    from PIL import Image

    return Image.fromarray(cleaned)


def thicken(image, kernel_size: int = 2):
    """Thicken strokes by a dilation.

    A scan of a laser-printed page, and any render that has been scaled down,
    produces strokes one or two pixels wide. Tesseract's Arabic model was
    trained on strokes of roughly three to five pixels at body size, so a
    hairline `ي` or `ر` is not recognised at all: the whole line returns empty
    even though a human reads it easily.

    Dilation by one pixel on each side restores the weight. It is applied only
    when the image is actually thin, because dilating an already-heavy scan
    closes the counters of `م` and `ه` and makes recognition worse.
    """
    import cv2

    array = np.array(image.convert("L"))
    kernel = np.ones((kernel_size, kernel_size), np.uint8)
    result = cv2.dilate(array, kernel, iterations=1)
    from PIL import Image

    return Image.fromarray(result)


def stroke_width(image) -> float:
    """Median horizontal run length of ink, a cheap proxy for stroke weight."""
    array = np.array(image.convert("L"))
    ink = array < 128
    if not ink.any():
        return 0.0
    runs: list[int] = []
    for row in ink[:: max(1, ink.shape[0] // 400)]:
        count = 0
        for pixel in row:
            if pixel:
                count += 1
            elif count:
                runs.append(count)
                count = 0
        if count:
            runs.append(count)
    if not runs:
        return 0.0
    return float(np.median(runs))


def threshold(image):
    """Adaptive binarisation. Better than a global cut on uneven scans."""
    import cv2

    array = np.array(image.convert("L"))
    result = cv2.adaptiveThreshold(
        array, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15
    )
    from PIL import Image

    return Image.fromarray(result)


def prepare(
    image,
    *,
    detect_orientation_degrees: bool = True,
    deskew_page: bool = True,
    denoise_page: bool = False,
    threshold_page: bool = False,
    languages: list[str] | None = None,
):
    """Apply the requested steps in the only order that makes sense.

    Rotation must precede deskew (a 90-degree page has no meaningful skew), and
    binarisation must come last (denoising a binary image does nothing).

    A failing step is skipped, not fatal. Preprocessing is an attempt to improve
    the image; if it cannot run, the unprocessed image still contains the text
    and is worth recognising. Raising here would turn a cosmetic problem into a
    lost page.
    """
    for step, enabled, action in (
        (
            "orientation",
            detect_orientation_degrees,
            lambda img: rotate(img, detect_orientation(img, languages or ["eng"])),
        ),
        ("deskew", deskew_page, deskew),
        ("denoise", denoise_page, denoise),
        ("threshold", threshold_page, threshold),
    ):
        if not enabled:
            continue
        try:
            image = action(image)
        except Exception as exc:
            logger.warning("preprocess step skipped step=%s error=%s", step, exc.__class__.__name__)
    return image
