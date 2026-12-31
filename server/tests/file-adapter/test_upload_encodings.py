"""
JSON and HTML uploads saved in an encoding other than plain UTF-8, such as
Windows PowerShell output (BOM or UTF-16) and legacy windows-1252 pages.
"""

import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).parent.parent.parent.absolute()))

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
