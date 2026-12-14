"""Arabic text normalisation, for search only.

Every function here is lossy on purpose. It exists so that a search for
"المحكمه" finds "المحكمة", and so that a date written with Arabic-Indic digits
matches one written with Latin digits. It must never be applied to text that is
displayed, quoted in a judgment, or used as evidence: the transformations below
change characters, and a changed character in a legal quotation is a different
document.

The raw text is always returned alongside, and `text` in the API response is
never normalised.
"""

from __future__ import annotations

import re
import unicodedata

# Arabic-Indic and Eastern Arabic-Indic digits to Latin. Courts in Yemen print
# both, often in the same document.
_DIGIT_MAP = {
    ord("٠"): "0", ord("١"): "1", ord("٢"): "2", ord("٣"): "3", ord("٤"): "4",
    ord("٥"): "5", ord("٦"): "6", ord("٧"): "7", ord("٨"): "8", ord("٩"): "9",
    ord("۰"): "0", ord("۱"): "1", ord("۲"): "2", ord("۳"): "3", ord("۴"): "4",
    ord("۵"): "5", ord("۶"): "6", ord("۷"): "7", ord("۸"): "8", ord("۹"): "9",
}

# Tatweel is a pure elongation glyph with no phonetic value.
_TATWEEL = "\u0640"

# Bidi control characters. Tesseract emits U+200E/U+200F around words, and PDFs
# carry the embedding controls. They render as nothing but are real characters,
# so a word carrying one does not equal the same word without it: a search for
# "مبلغ" would not match "مبلغ\u200f". layout._clean_word strips them from the
# displayed text, but normalisation must not depend on having been called after
# it, because it is also applied to text arriving from elsewhere.
_BIDI_CONTROLS = re.compile(
    r"[\u200E\u200F\u061C\u202A-\u202E\u2066-\u2069]"
)

# Harakat and Quranic annotation marks. Removing them makes vocalised and
# unvocalised spellings compare equal.
_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")

_WHITESPACE = re.compile(r"\s+")


def _fold_presentation_forms(text: str) -> str:
    """Map Arabic presentation forms (U+FB50..U+FEFF) to their base letters.

    Some PDFs and older scanners emit contextual glyphs instead of the plain
    letters, so the same word has two different byte sequences depending on how
    it was produced.
    """
    out: list[str] = []
    for char in text:
        if "\uFB50" <= char <= "\uFEFF":
            decomposed = unicodedata.normalize("NFKC", char)
            out.append(decomposed)
        else:
            out.append(char)
    return "".join(out)


def normalize_for_search(text: str) -> str:
    """Produce the search form of `text`.

    Steps, in order: presentation forms folded, tatweel removed, diacritics
    removed, alef variants unified to bare alef, yeh/alef-maqsura unified,
    teh-marbuta unified to heh, digits to Latin, whitespace collapsed.

    The result is for matching only. It is returned in a separate field and is
    never written back over the recognised text.
    """
    if not text:
        return ""

    text = _fold_presentation_forms(text)
    text = text.replace(_TATWEEL, "")
    text = _BIDI_CONTROLS.sub("", text)
    text = _DIACRITICS.sub("", text)
    text = text.translate(_DIGIT_MAP)

    # Alef with hamza above/below and alef with madda all sort as bare alef.
    text = re.sub(r"[\u0622\u0623\u0625]", "\u0627", text)
    # Alef maqsura and Farsi yeh both sort as yeh.
    text = re.sub(r"[\u0649\u06CC]", "\u064A", text)
    # Teh marbuta sorts as heh for matching ("محكمة" vs "محكمه").
    text = text.replace("\u0629", "\u0647")
    # Hamza on waw/yeh standalone forms.
    text = text.replace("\u0624", "\u0648").replace("\u0626", "\u064A")

    text = _WHITESPACE.sub(" ", text).strip()
    return text


NORMALIZATION_DOC = (
    "Search-only: presentation forms folded (NFKC), tatweel U+0640 removed, "
    "bidi controls U+200E/U+200F/U+061C/U+202A-U+202E/U+2066-U+2069 removed, "
    "harakat U+0610-U+065F/U+06D6-U+06ED removed, alef variants U+0622/U+0623/U+0625 "
    "-> U+0627, alef-maqsura U+0649 and Farsi yeh U+06CC -> U+064A, teh-marbuta "
    "U+0629 -> U+0647, hamza forms U+0624/U+0626 -> U+0648/U+064A, Arabic-Indic and "
    "Eastern Arabic-Indic digits -> Latin, whitespace collapsed. Lossy by design; "
    "never use for display or quotation."
)
