"""
JSON and HTML uploads saved in an encoding other than plain UTF-8, such as
Windows PowerShell output (BOM or UTF-16) and legacy windows-1252 pages.
"""

import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).parent.parent.parent.absolute()))

from services.file_processing.html_charsets import HTML_CHARSETS
from services.file_processing.html_processor import HTMLProcessor
from services.file_processing.json_processor import JSONProcessor


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
async def test_json_upload_encodings(encoding):
    result = await JSONProcessor().extract('{"city": "Zürich"}'.encode(encoding), "a.json")

    assert "Zürich" in result.text
    assert result.metadata["keys"] == "city"


@pytest.mark.parametrize("encoding, charset", [
    ("utf-8", ""),
    ("utf-8-sig", ""),
    ("utf-16", ""),
    ("windows-1252", '<meta charset="windows-1252">'),
    ("windows-1252", ""),
    ("shift_jis", '<meta charset="shift_jis">'),
])
async def test_html_upload_encodings(encoding, charset):
    word = "東京" if encoding == "shift_jis" else "Zürich"
    page = f'<html><head>{charset}<title>{word}</title></head><body><p>{word}</p></body></html>'

    result = await HTMLProcessor().extract(page.encode(encoding), "a.html")

    assert result.text == f"Title: {word}\n\n{word} {word}"


def _page(body, charset=""):
    meta = f'<meta charset="{charset}">' if charset else ""
    return f"<html><head>{meta}</head><body><p>{body}</p></body></html>"


GERMAN = "Die Stadt Zürich ist schön. " * 40


@pytest.mark.parametrize("data, expected", [
    pytest.param(_page(GERMAN, "utf-8").encode() + b"\xff", GERMAN.strip() + " \ufffd", id="utf-8-one-bad-byte"),
    pytest.param(_page("東京①", "shift_jis").encode("cp932"), "東京①", id="shift_jis-is-cp932"),
    pytest.param(_page("東京 镕", "gb2312").encode("gbk"), "東京 镕", id="gb2312-is-gbk"),
    pytest.param(_page("똠방각하", "euc-kr").encode("cp949"), "똠방각하", id="euc-kr-is-cp949"),
    pytest.param(_page("“Zürich” €5", "iso-8859-1").encode("cp1252"), "“Zürich” €5", id="iso-8859-1-is-cp1252"),
    pytest.param(_page("Zürich").encode("utf-16-le"), "Zürich", id="utf-16-le-no-bom"),
    pytest.param(_page("Zürich").encode("utf-16-be"), "Zürich", id="utf-16-be-no-bom"),
    pytest.param("<p>Zürich</p> end".encode("utf-16")[:-1], "Zürich en\ufffd", id="utf-16-truncated"),
    pytest.param(_page("Zürich", "utf-16").encode() + b"\xff", "Zürich \ufffd", id="utf-16-label-on-utf-8-page"),
    pytest.param(_page("東京①", "x-sjis").encode("cp932"), "東京①", id="x-sjis-label"),
    pytest.param(_page("שלום", "iso-8859-8-i").encode("iso8859-8"), "שלום", id="iso-8859-8-i-label"),
    pytest.param(_page("Zürich", "idna").encode("cp1252"), "Zürich", id="python-codec-not-a-charset"),
    pytest.param(_page("Zürich", "no-such-charset").encode("cp1252"), "Zürich", id="unknown-charset"),
])
async def test_html_imperfect_encodings(data, expected):
    result = await HTMLProcessor().extract(data, "a.html")

    assert result.text == expected


@pytest.mark.parametrize("codec", sorted(set(HTML_CHARSETS.values())))
def test_html_charset_codecs_tolerate_invalid_bytes(codec):
    assert b"<p>ok</p> \xff".decode(codec, errors="replace").startswith("<p>ok</p>")
