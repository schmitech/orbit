"""Set document text in PDF paragraphs: escaping, fonts per script and right-to-left lines.

ReportLab's standard fonts only cover Latin text. Everything else is set in DejaVu Sans, which matplotlib
ships and the charts already use, or in the Chinese, Japanese and Korean fonts that PDF viewers provide.
"""

import html
import logging
import os
import re
import unicodedata
from collections import Counter
from itertools import groupby
from typing import Any

from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Flowable, Paragraph

logger = logging.getLogger(__name__)

try:
    import arabic_reshaper
    from bidi import get_display

    # DejaVu Sans has no glyph for the one-character form of "Allah", so keep its letters.
    _reshaper = arabic_reshaper.ArabicReshaper({"delete_harakat": False, "ARABIC LIGATURE ALLAH": False})
    BIDI_AVAILABLE = True
except ImportError:
    BIDI_AVAILABLE = False

_DEJAVU = "DejaVuSans"
_DEJAVU_BOLD = "DejaVuSans-Bold"

# Keeps the letters on its two sides from joining, as Persian needs. Not drawn itself.
_NON_JOINER = "\N{ZERO WIDTH NON-JOINER}"

# get_display() orders brackets but doesn't mirror them in right-to-left text. A mark placed after each one shows
# which need it: the mark ends up on its left there.
_MARK = "\N{COMBINING GRAPHEME JOINER}"
_MIRRORED = str.maketrans("()[]{}<>«»‹›≤≥", ")(][}{><»«›‹≥≤")
_BRACKET = re.compile(r"[()\[\]{}<>«»‹›≤≥]")
_MARKED_BRACKET = re.compile(f"{_MARK}({_BRACKET.pattern})|({_BRACKET.pattern}){_MARK}")

# Chinese, Japanese and Korean blocks, including their punctuation and full-width forms
_CJK_RANGES = (
    (0x1100, 0x11FF), (0x2E80, 0x9FFF), (0xAC00, 0xD7AF), (0xF900, 0xFAFF), (0xFE30, 0xFE4F), (0xFF00, 0xFFEF),
)


def _is_latin(ch: str) -> bool:
    """True if ReportLab's standard fonts have the character."""
    if ord(ch) <= 0xFF:
        return True
    try:
        ch.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True


def _is_cjk(ch: str) -> bool:
    return any(lo <= ord(ch) <= hi for lo, hi in _CJK_RANGES)


def _is_hangul(ch: str) -> bool:
    return 0xAC00 <= ord(ch) <= 0xD7AF or 0x1100 <= ord(ch) <= 0x11FF


def _dejavu_for(font: str) -> str:
    return _DEJAVU_BOLD if "Bold" in font else _DEJAVU


def _is_rtl_char(ch: str) -> bool:
    return unicodedata.bidirectional(ch) in ("R", "AL")


def is_rtl(text: str) -> bool:
    """True if at least half of the letters are written right to left."""
    rtl = sum(_is_rtl_char(ch) for ch in text)
    return rtl > 0 and rtl >= sum(unicodedata.bidirectional(ch) == "L" for ch in text)


def _dejavu_glyphs() -> dict:
    """Register DejaVu Sans once and return its characters, or none if matplotlib is missing."""
    if _DEJAVU not in pdfmetrics.getRegisteredFontNames():
        try:
            import matplotlib

            font_dir = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
            for name in (_DEJAVU_BOLD, _DEJAVU):
                pdfmetrics.registerFont(TTFont(name, os.path.join(font_dir, f"{name}.ttf")))
        except (ImportError, OSError) as exc:
            logger.warning("DejaVu Sans is not available, PDFs can only show Latin and CJK text: %s", exc)
            return {}
    return pdfmetrics.getFont(_DEJAVU).face.charToGlyph


class PDFText:
    """Builds the paragraphs of one document."""

    def __init__(self, document: str) -> None:
        self._glyphs = _dejavu_glyphs()
        self._missing: Counter = Counter()
        self._has_rtl = False
        self._cjk_font = self._pick_cjk_font(document)

    @staticmethod
    def _pick_cjk_font(text: str) -> str:
        """Han characters are shared, so the rest of the document decides which language they are in."""
        if any(0x3040 <= ord(ch) <= 0x30FF for ch in text):
            name = "HeiseiKakuGo-W5"
        elif any(_is_hangul(ch) for ch in text):
            name = "HYGothic-Medium"
        else:
            name = "STSong-Light"
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(UnicodeCIDFont(name))
        return name

    def paragraph(self, text: str, style: ParagraphStyle) -> Flowable:
        text = self._replace_missing(unicodedata.normalize("NFC", text))
        style = ParagraphStyle(f"{style.name}Text", parent=style, fontName=self._text_font(text, style.fontName))
        if any(_is_rtl_char(ch) for ch in text):
            self._has_rtl = True
            return _BidiParagraph(self, text, style)
        text = text.replace(_NON_JOINER, "")
        if any(_is_cjk(ch) and not _is_hangul(ch) for ch in text):
            style = ParagraphStyle(f"{style.name}CJK", parent=style, wordWrap="CJK")
        return Paragraph(self.markup(text, style.fontName), style)

    def _replace_missing(self, text: str) -> str:
        """Replace characters that no font has by their plain form, or by "?"."""
        return "".join(ch if self._has_glyph(ch) else self._plain_form(ch) for ch in text
                       if ch == _NON_JOINER or unicodedata.category(ch) != "Cf")

    def _has_glyph(self, ch: str) -> bool:
        return _is_latin(ch) or _is_cjk(ch) or ord(ch) in self._glyphs or ch == _NON_JOINER

    def _plain_form(self, ch: str) -> str:
        plain = "".join(c for c in unicodedata.normalize("NFKD", ch) if self._has_glyph(c))
        if not plain:
            self._missing[unicodedata.name(ch, "UNKNOWN").split()[0]] += 1
        return plain or "?"

    def log_problems(self) -> None:
        if self._has_rtl and not BIDI_AVAILABLE:
            logger.warning("Install arabic-reshaper and python-bidi to join and order right-to-left text in PDFs")
        if self._missing:
            scripts = ", ".join(f"{script} ({count})" for script, count in self._missing.most_common())
            logger.warning("PDF has '?' for characters that its fonts don't have: %s", scripts)

    @staticmethod
    def _text_font(text: str, font: str) -> str:
        """Set text in another alphabet in DejaVu Sans throughout; a lone symbol such as "≥" doesn't change the rest."""
        if any(ch.isalpha() and not _is_latin(ch) and not _is_cjk(ch) for ch in text):
            return _dejavu_for(font)
        return font

    def _runs(self, text: str, font: str) -> list[tuple[str, str]]:
        """Split text into (font, text) pairs."""
        def font_for(ch: str) -> str:
            if _is_cjk(ch):
                return self._cjk_font
            return font if _is_latin(ch) else _dejavu_for(font)

        return [(name, "".join(chars)) for name, chars in groupby(text, key=font_for)]

    def markup(self, text: str, font: str) -> str:
        """Escape text for a ReportLab paragraph and mark the parts that need another font."""
        return "".join(
            html.escape(run, quote=False) if name == font
            else f'<font name="{name}">{html.escape(run, quote=False)}</font>'
            for name, run in self._runs(text, font)
        )

    def width(self, text: str, font: str, size: float) -> float:
        text = _join_letters("".join(ch if self._has_glyph(ch) else "?" for ch in text))
        font = self._text_font(text, font)
        return sum(pdfmetrics.stringWidth(run, name, size) for name, run in self._runs(text, font))


def _join_letters(text: str) -> str:
    """Swap Arabic letters for the forms they take inside a word."""
    if BIDI_AVAILABLE and any(_is_rtl_char(ch) for ch in text):
        text = _reshaper.reshape(text)
    return text.replace(_NON_JOINER, "")


def _display_order(line: str, rtl: bool) -> str:
    """Put one line in the order in which it is drawn, from left to right."""
    line = _join_letters(line)
    if not BIDI_AVAILABLE:
        return line
    marked = _BRACKET.sub(rf"\g<0>{_MARK}", line)
    return _MARKED_BRACKET.sub(
        lambda match: match[1].translate(_MIRRORED) if match[1] else match[2],
        get_display(marked, base_dir="R" if rtl else "L"),
    )


class _BidiParagraph(Flowable):
    """A paragraph with right-to-left text.

    Lines have to be broken in reading order and only then put in display order, so the text is laid out
    once the width is known.
    """

    def __init__(self, pdf_text: PDFText, text: str, style: ParagraphStyle) -> None:
        super().__init__()
        self._pdf_text = pdf_text
        self._words = text.split()
        self._rtl = is_rtl(text)
        self.style = style
        if self._rtl:
            self.style = ParagraphStyle(
                f"{style.name}RTL", parent=style,
                alignment=TA_RIGHT if style.alignment == TA_LEFT else style.alignment,
                leftIndent=style.rightIndent, rightIndent=style.leftIndent,
            )

    def _width(self, text: str) -> float:
        return self._pdf_text.width(text, self.style.fontName, self.style.fontSize)

    def _lines(self, max_width: float) -> list[str]:
        space = self._width(" ")
        lines = []
        line = ""
        used = 0.0
        for word in self._words:
            width = self._width(word)
            if line and used + space + width <= max_width:
                line = f"{line} {word}"
                used += space + width
                continue
            if line:
                lines.append(line)
            while width > max_width and len(word) > 1:  # longer than a whole line
                cut = next((end for end in range(len(word) - 1, 1, -1) if self._width(word[:end]) <= max_width), 1)
                lines.append(word[:cut])
                word = word[cut:]
                width = self._width(word)
            line, used = word, width
        return [*lines, line]

    def wrap(self, avail_width: float, avail_height: float) -> tuple[float, float]:
        lines = self._lines(avail_width - self.style.leftIndent - self.style.rightIndent)
        markup = "<br/>".join(
            self._pdf_text.markup(_display_order(line, self._rtl), self.style.fontName) for line in lines
        )
        self._paragraph = Paragraph(markup, self.style)
        self.width, self.height = self._paragraph.wrap(avail_width, avail_height)
        return self.width, self.height

    def split(self, avail_width: float, avail_height: float) -> list[Any]:
        self.wrap(avail_width, avail_height)
        return self._paragraph.split(avail_width, avail_height)

    def draw(self) -> None:
        self._paragraph.drawOn(self.canv, 0, 0)
