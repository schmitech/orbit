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
from reportlab.pdfbase.ttfonts import TTFError, TTFont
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

# The fonts aren't embedded, so what they can show depends on the viewer. Viewers reliably have the characters of the
# first encoding. Those that only the second one adds are used when no font has them in its first.
_CJK_FONTS = {
    "STSong-Light": ("gb2312", "gbk"),
    "MSung-Light": ("big5", "cp950"),
    "HeiseiKakuGo-W5": ("shift_jis", "cp932"),
    "HYGothic-Medium": ("euc_kr", "cp949"),
}

# Characters that the Japanese font has but neither of its encodings covers, such as "ゔ". Taken from Adobe's
# UniJIS-UCS2-H, which ReportLab doesn't include; PDFium draws them all. The simplified Chinese table lists thousands
# more, but PDFium leaves most of those blank.
_JAPANESE_EXTRA_RANGES = (
    (0x2E83, 0x2E83), (0x2E85, 0x2E85), (0x2E87, 0x2E87), (0x2E89, 0x2E89), (0x2E8B, 0x2E90), (0x2E92, 0x2E99),
    (0x2E9B, 0x2E9B), (0x2E9F, 0x2EA4), (0x2EA6, 0x2EA6), (0x2EA8, 0x2EAE), (0x2EB1, 0x2EB3), (0x2EB7, 0x2EB7),
    (0x2EB9, 0x2EB9), (0x2EBC, 0x2EC4), (0x2EC6, 0x2EC6), (0x2ECA, 0x2ECA), (0x2ECC, 0x2ECD), (0x2ECF, 0x2ECF),
    (0x2ED1, 0x2ED2), (0x2ED6, 0x2ED8), (0x2EDD, 0x2EDF), (0x2EE4, 0x2EE4), (0x2EE8, 0x2EE9), (0x2EEB, 0x2EEB),
    (0x2EED, 0x2EED), (0x2EEF, 0x2EEF), (0x2EF2, 0x2EF2), (0x2F00, 0x2FD5), (0x3004, 0x3004), (0x3020, 0x3020),
    (0x3030, 0x3030), (0x3033, 0x3036), (0x3094, 0x3094), (0x30F7, 0x30FA), (0x322A, 0x3243), (0x3280, 0x32B0),
    (0x32D0, 0x32FE), (0x3300, 0x332A), (0x332D, 0x3356), (0x3371, 0x3371), (0x337F, 0x33D7), (0x33DA, 0x33DA),
    (0x3402, 0x3402), (0x3405, 0x3405), (0x3427, 0x3427), (0x3488, 0x3488), (0x34DB, 0x34DB), (0x351F, 0x351F),
    (0x353E, 0x353E), (0x378D, 0x378D), (0x37E2, 0x37E2), (0x3AF3, 0x3AF3), (0x3B22, 0x3B22), (0x3B88, 0x3B88),
    (0x3E8A, 0x3E8A), (0x3EDA, 0x3EDA), (0x3FB1, 0x3FB1), (0x4093, 0x4093), (0x4103, 0x4103), (0x4264, 0x4264),
    (0x4293, 0x4293), (0x440C, 0x440C), (0x4453, 0x4453), (0x457A, 0x457A), (0x4665, 0x4665), (0x46AE, 0x46AE),
    (0x4BE8, 0x4BE8), (0xFE32, 0xFE32), (0xFFE8, 0xFFE8),
)


def _is_latin(ch: str) -> bool:
    """True if ReportLab's standard fonts have the character."""
    return ord(ch) <= 0xFF or _can_encode(ch, "cp1252")


def _can_encode(ch: str, encoding: str) -> bool:
    try:
        ch.encode(encoding)
    except UnicodeEncodeError:
        return False
    return True


def _in_ranges(ch: str, ranges: tuple[tuple[int, int], ...]) -> bool:
    return any(lo <= ord(ch) <= hi for lo, hi in ranges)


def _is_cjk(ch: str) -> bool:
    return _in_ranges(ch, _CJK_RANGES)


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
        except (ImportError, OSError, TTFError) as exc:
            logger.warning("DejaVu Sans is not available, PDFs can only show Latin and CJK text: %s", exc)
            return {}
    return pdfmetrics.getFont(_DEJAVU).face.charToGlyph


def _register_cjk_font(name: str) -> None:
    if name in pdfmetrics.getRegisteredFontNames():
        return
    font = UnicodeCIDFont(name)
    if name == "MSung-Light":
        font.encodingName = "UniCNS-UCS2-H"  # ReportLab pairs it with the simplified Chinese encoding
    pdfmetrics.registerFont(font)


class PDFText:
    """Builds the paragraphs of one document."""

    def __init__(self, document: str) -> None:
        self._glyphs = _dejavu_glyphs()
        self._missing: Counter = Counter()
        self._has_rtl = False
        self._cjk_order = self._order_cjk_fonts(document, self._default_cjk_order(document))

    @staticmethod
    def _default_cjk_order(text: str) -> list[str]:
        """Kana and Hangul decide between fonts that have equally much of the document."""
        first = []
        if any(0x3040 <= ord(ch) <= 0x30FF for ch in text):
            first.append("HeiseiKakuGo-W5")
        if any(_is_hangul(ch) for ch in text):
            first.append("HYGothic-Medium")
        return first + [name for name in _CJK_FONTS if name not in first]

    @staticmethod
    def _order_cjk_fonts(text: str, order: list[str]) -> list[str]:
        """Put the font that has most of the text first, and keep the order of equals."""
        counts = Counter(ch for ch in text if _is_cjk(ch))
        if not counts:
            return order
        return sorted(order, reverse=True, key=lambda name: sum(
            count for ch, count in counts.items() if _can_encode(ch, _CJK_FONTS[name][0])))

    @staticmethod
    def _cjk_font(ch: str, order: list[str]) -> str | None:
        """The first font that has a Chinese, Japanese or Korean character, or None if no font has it."""
        for level in (0, 1):
            for name in order:
                if _can_encode(ch, _CJK_FONTS[name][level]):
                    return name
        return "HeiseiKakuGo-W5" if _in_ranges(ch, _JAPANESE_EXTRA_RANGES) else None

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
        if _is_latin(ch) or ord(ch) in self._glyphs or ch == _NON_JOINER:
            return True
        return _is_cjk(ch) and self._cjk_font(ch, self._cjk_order) is not None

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
        order = self._order_cjk_fonts(text, self._cjk_order)

        def font_for(ch: str) -> str:
            if _is_cjk(ch) and (cjk_font := self._cjk_font(ch, order)):
                _register_cjk_font(cjk_font)
                return cjk_font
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

    def _fitting_length(self, word: str, start: int, max_width: float) -> int:
        """How many characters of a word fit on a line from start on, at least one.

        Copies and measures little more than the line itself.
        """
        left = len(word) - start
        fits, too_long = 1, 2
        while too_long <= left and self._width(word[start:start + too_long]) <= max_width:
            fits, too_long = too_long, too_long * 2
        too_long = min(too_long, left + 1)
        while too_long - fits > 1:
            middle = (fits + too_long) // 2
            if self._width(word[start:start + middle]) <= max_width:
                fits = middle
            else:
                too_long = middle
        return fits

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
            if width > max_width:  # longer than a whole line
                start = 0
                while (cut := self._fitting_length(word, start, max_width)) < len(word) - start:
                    lines.append(word[start:start + cut])
                    start += cut
                word = word[start:]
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
