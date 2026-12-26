"""Tests for the text of generated PDFs: other alphabets, right-to-left text and markup characters."""

import io
import logging
import os
import sys
import unicodedata

import pytest
from pypdf import PdfReader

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
