"""Tests for the text of generated PDFs: other alphabets, right-to-left text and markup characters."""

import io
import logging
import os
import sys
import unicodedata
from itertools import pairwise

import pytest
from pypdf import PdfReader
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from ai_services.services.document_generation_service import DocumentRenderer, pdf_text

needs_bidi = pytest.mark.skipif(not pdf_text.BIDI_AVAILABLE, reason="arabic-reshaper and python-bidi not installed")


def _render(body="", title="Report", **section):
    spec = {"title": title, "sections": [{"heading": "Section", "body": body, **section}], "metadata": {}}
    return PdfReader(io.BytesIO(DocumentRenderer().render(spec, "pdf"))).pages[0]


def _fonts(page):
    return {str(font.get_object()["/BaseFont"]) for font in page["/Resources"]["/Font"].values()}


def _drawn(word):
    """An Arabic word as it is drawn, from left to right: joined forms in reverse. Other words stay the same."""
    letters = word.strip("()")
    if not pdf_text.is_rtl(letters):
        return word
    return word.replace(letters, pdf_text._reshaper.reshape(letters)[::-1])


@pytest.mark.parametrize("text", [
    "Выручка выросла на 12%",
    "Τα έσοδα αυξήθηκαν",
    "İstanbul'da satışlar arttı",
    "Doanh thu tăng trưởng mạnh ở Việt Nam",
    "第一季度收入增长，使用 ORBIT 平台",
    "売上は前年比で増加しました",
    "매출이 12% 증가했습니다",
    "x ≥ 3 → stop, €5",
])
def test_text_is_kept(text):
    page = _render(text, title=text, bullet_points=[text], table=[["A", "B"], ["1", text]])
    extracted = "".join(page.extract_text().split())
    assert extracted.count("".join(text.split())) == 4
    assert "?" not in extracted


@pytest.mark.parametrize("text", [
    "if x<y then z",
    "a <br> b, <b>bold",
    "List<String> and <Save>",
    "Tom & Jerry, 5 > 4, &amp;",
])
def test_markup_characters_are_shown(text):
    page = _render(text, title=text, bullet_points=[text], table=[[text, "B"], ["1", text]])
    extracted = "".join(page.extract_text().split())
    assert extracted.count("".join(text.split())) == 5


def test_english_text_keeps_the_standard_fonts():
    fonts = _fonts(_render("Revenue grew 12% — “strong” results, café 🚀", bullet_points=["Point"]))
    assert fonts <= {"/Helvetica", "/Helvetica-Bold", "/Helvetica-Oblique"}


@needs_bidi
@pytest.mark.parametrize("line, rtl, words", [
    ("نمو المبيعات والحمد لله", True, ["لله", "والحمد", "المبيعات", "نمو"]),
    ("منصة ORBIT v2.4 (RAG) نمت 12% (جدا)", True, ["(جدا)", "%12", "نمت", "ORBIT", "v2.4", "(RAG)", "منصة"]),
    ("إذا كان x<y فأعد", True, ["فأعد", "x<y", "كان", "إذا"]),
    ("The name is منصة (API) here.", False, ["The", "name", "is", "منصة", "(API)", "here."]),
])
def test_right_to_left_words_are_joined_and_ordered(line, rtl, words):
    assert pdf_text.is_rtl(line) == rtl
    assert pdf_text._display_order(line, rtl).split() == [_drawn(word) for word in words]


@needs_bidi
def test_arabic_text_is_kept():
    text = "منصة الذكاء: نمو 12% والحمد لله"
    page = _render(text, title=text, bullet_points=[text], table=[["أ", "ب"], ["1", text]])
    extracted = unicodedata.normalize("NFKC", page.extract_text())
    assert "?" not in extracted
    for word in ("منصة", "نمو", "12", "والحمد", "لله"):
        assert extracted.count(word) == 4


@needs_bidi
def test_wrapped_arabic_reads_from_top_to_bottom():
    words = [f"كلمة{i}" for i in range(60)]
    page = _render(" ".join(words))
    lines = [line for line in page.extract_text().splitlines() if unicodedata.normalize("NFKC", line).count("ة") > 1]
    assert len(lines) > 2
    numbers = [int(number) for line in lines for number in reversed("".join(
        ch if ch.isdigit() else " " for ch in line).split())]
    assert numbers == list(range(60))


def test_long_arabic_text_continues_on_the_next_page():
    words = [f"كلمة{i}" for i in range(1500)]
    spec = {"title": "T", "sections": [{"body": " ".join(words)}], "metadata": {}}
    pages = PdfReader(io.BytesIO(DocumentRenderer().render(spec, "pdf"))).pages
    text = " ".join("".join(ch if ch.isdigit() else " " for ch in page.extract_text()) for page in pages)
    assert len(pages) > 1
    assert sorted(int(number) for number in text.split()) == list(range(1500))


@needs_bidi
def test_persian_non_joiner_separates_letters():
    assert pdf_text._display_order("کتاب\N{ZERO WIDTH NON-JOINER}ها", True) == _drawn("ها") + _drawn("کتاب")


@needs_bidi
def test_arabic_table_starts_on_the_right():
    page = _render(table=[["المنطقة", "المبيعات"], ["أوروبا", "$1.9M"]])
    left_edges = {}

    def visit(text, cm, tm, _font, _size):
        left_edges[unicodedata.normalize("NFKC", text.strip())] = tm[4] + cm[4]

    page.extract_text(visitor_text=visit)
    assert left_edges["المبيعات"] < left_edges["المنطقة"]


def test_unsupported_script_is_logged(caplog):
    with caplog.at_level(logging.WARNING):
        assert "???" in _render("Total: ไทย").extract_text()
    assert "THAI (3)" in caplog.text


def test_without_the_right_to_left_packages(monkeypatch, caplog):
    monkeypatch.setattr(pdf_text, "BIDI_AVAILABLE", False)
    with caplog.at_level(logging.WARNING):
        assert "م" in _render("مرحبا").extract_text()
    assert "arabic-reshaper and python-bidi" in caplog.text


def test_without_dejavu_sans(monkeypatch, caplog):
    monkeypatch.setattr(pdf_text, "_dejavu_glyphs", dict)
    with caplog.at_level(logging.WARNING):
        assert "Total: ???" in _render("Total: Мир").extract_text()
    assert "CYRILLIC (3)" in caplog.text


def test_without_the_dejavu_font_files(monkeypatch, caplog, tmp_path):
    import matplotlib

    for name in ("DejaVuSans", "DejaVuSans-Bold"):
        monkeypatch.delitem(pdfmetrics._fonts, name, raising=False)
    monkeypatch.setattr(matplotlib, "get_data_path", lambda: str(tmp_path))
    with caplog.at_level(logging.WARNING):
        assert "plain english" in _render("plain english").extract_text()
    assert "DejaVu Sans is not available" in caplog.text


@pytest.mark.parametrize("text, fonts", [
    ("第一季度收入增长，使用这个平台。产品名为", {"STSong-Light"}),
    ("第一季度收入增长，使用这个平台。产品名为 メーター", {"STSong-Light", "HeiseiKakuGo-W5"}),  # "ー" is only Japanese
    ("第一季度收入增长，使用这个平台。产品名为 매출", {"STSong-Light", "HYGothic-Medium"}),
    ("臺灣營業額與資產負債表報告", {"MSung-Light"}),
    ("売上は前年比で増加しました", {"HeiseiKakuGo-W5"}),
    ("カタカナ", {"HeiseiKakuGo-W5"}),
    ("매출이 증가했습니다", {"HYGothic-Medium"}),
    ("朱镕基", {"STSong-Light"}),  # the second character is in GBK but not in GB 2312
])
def test_cjk_characters_use_a_font_that_has_them(text, fonts):
    builder = pdf_text.PDFText(text)
    runs = builder._runs(text.replace(" ", ""), "Helvetica")
    assert {name for name, _ in runs} == fonts
    for name, run in runs:
        for ch in run:
            assert any(pdf_text._can_encode(ch, encoding) for encoding in pdf_text._CJK_FONTS[name])


def test_each_paragraph_of_a_mixed_document_uses_its_own_font():
    texts = {"收入增长，使用平台": "STSong-Light", "臺灣資產": "MSung-Light", "売上は増加": "HeiseiKakuGo-W5"}
    builder = pdf_text.PDFText(" ".join(texts))
    for text, font in texts.items():
        assert builder._runs(text, "Helvetica") == [(font, text)]


def test_traditional_chinese_uses_its_own_encoding():
    fonts = [font.get_object() for font in _render("臺灣營業額")["/Resources"]["/Font"].values()]
    assert [font["/Encoding"] for font in fonts if font["/BaseFont"] == "/MSung-Light"] == ["/UniCNS-UCS2-H"]


@pytest.mark.parametrize("text", ["ゔぁいおりん", "㐂寿", "ヷ〠㋐"])
def test_japanese_characters_outside_the_legacy_encodings_are_kept(text, caplog):
    with caplog.at_level(logging.WARNING):
        page = _render(text)
    assert text in page.extract_text()
    assert "/HeiseiKakuGo-W5" in _fonts(page)
    assert "PDF has '?'" not in caplog.text


def test_cjk_character_without_a_font_is_logged(caplog):
    with caplog.at_level(logging.WARNING):
        assert "?" in _render("中文 \u4dae").extract_text()
    assert "CJK (1)" in caplog.text


class _SliceCounter(str):
    """A string that counts the characters copied out of it."""

    copied = 0

    def __getitem__(self, key):
        part = super().__getitem__(key)
        self.copied += len(part)
        return part


def test_long_word_in_right_to_left_text_is_handled_a_line_at_a_time(monkeypatch):
    word = _SliceCounter("aB3" * 4000)
    builder = pdf_text.PDFText("")
    paragraph = pdf_text._BidiParagraph(builder, "مرحبا", ParagraphStyle("Body"))
    paragraph._words.append(word)
    measured = []
    width = builder.width
    monkeypatch.setattr(builder, "width", lambda text, *args: measured.append(len(text)) or width(text, *args))
    lines = paragraph._lines(450)
    assert "".join(lines[1:]) == word
    assert all(width(line, "Helvetica", 10) <= 450 for line in lines)
    assert all(width(line + following[0], "Helvetica", 10) > 450 for line, following in pairwise(lines[1:]))
    assert sum(measured) < 20 * len(word)
    assert word.copied < 20 * len(word)
