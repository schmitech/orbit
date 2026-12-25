"""Tests for the markdown clean-up applied to chat responses."""

import pytest
from utils.text_utils import TEXT_LIBS_AVAILABLE, _fix_markdown_syntax, fix_text_formatting


@pytest.mark.parametrize("text", [
    "**Note:** read this.",
    "*Emphasis* at start.",
    "Intro\n\n---\n\nAfter rule",
    "3.14 is pi.",
    "-5 degrees outside.",
])
def test_line_starts_that_are_not_list_items_are_left_alone(text):
    assert _fix_markdown_syntax(text) == text


@pytest.mark.parametrize("text", [
    "```python\nx = a * b * c\n```",
    "```python\n    indented()\n```",
    "```\n__init__ and __ spaced __\n```",
])
def test_code_blocks_are_not_rewritten(text):
    assert _fix_markdown_syntax(text) == text


def test_intended_fixes_still_apply():
    assert _fix_markdown_syntax("- item one\n-item two") == "- item one\n- item two"
    assert _fix_markdown_syntax("1.First\n2.Second") == "1. First\n2. Second"
    assert _fix_markdown_syntax("#Title") == "# Title"
    assert _fix_markdown_syntax("Text * spaced * here") == "Text *spaced* here"


def test_code_fence_gets_newlines_without_an_extra_blank_line():
    assert _fix_markdown_syntax("```python x = 1\n```") == "```python\nx = 1\n```"
    assert _fix_markdown_syntax("Before\n```\ncode\n```\nAfter") == "Before\n```\ncode\n```\nAfter"


@pytest.mark.parametrize("text", [
    "* one\n* two\n* three",
    "* **one** and **two**\n* three",
    "**a** and **b**",
    "*a* and *b*",
    "__a__ and __b__",
    "`x` and `y`",
    "**a *b* c** and **d**",
    "**الاسم:** علي و **المدينة:** النجف",
    "2 * 3 * 4 = 24",
    "area = (3/2) * (side) * x",
    "长 * 宽 * 高",
    "2 * 宽 *高",
    "Run `a * b * c` or `x[ i ]`.",
    "Quote a backtick with `` `x` ``.",
    "Type ` `` ` to open, or ` ``x ` or ` x`` `.",
    "**重点** 和 **注意**请看",
    "[\n  1,\n  2 ]",
    "- [ ] todo\n- [x] done",
    "#1 in its class",
    "#AI #OpenSource",
    "12 Main Street  \nSpringfield",
])
def test_valid_markdown_is_left_alone(text):
    assert _fix_markdown_syntax(text) == text


@pytest.mark.parametrize("text", [
    "```c++\nint x;\n```",
    "1. List the files:\n\n   ```bash\n   ls\n   ```\n\n2. Done",
    "- ```bash\n  ls\n  ```",
    "> ```\n> a * b * c\n> ```",
    "~~~\na * b * c\n~~~",
    "````markdown\n```\ncode\n```\n````",
    '```python\nfence = "```"\nx = a * b * c\n```',
    "Cut off:\n\n```python\nx = a * b * c",
])
def test_valid_code_blocks_are_left_alone(text):
    assert _fix_markdown_syntax(text) == text


@pytest.mark.parametrize("text, expected", [
    ("** Note: ** read this.", "**Note:** read this."),
    ("1. ** First ** and ** second **.", "1. **First** and **second**."),
    ("See ( * this * ).", "See ( *this* )."),
    ("__ bold __ and _ italic _", "__bold__ and _italic_"),
    ("** run ` ls ` **", "**run `ls`**"),
    ("** 注意 **请看", "**注意**请看"),
    ("这是 ** 重点 **是的", "这是 **重点**是的"),
    ("これは ** 重要 **です", "これは **重要**です"),
    ("这是 * 重点 *吗", "这是 *重点*吗"),
    ("说明 * 字 *表示", "说明 *字*表示"),
    ("[ docs ](https://example.com)", "[docs](https://example.com)"),
    ("##Section", "## Section"),
    ("trailing   \n\n\n\nspaces ", "trailing\n\nspaces"),
])
def test_padded_markers_are_tightened(text, expected):
    assert _fix_markdown_syntax(text) == expected


@pytest.mark.parametrize("libs_available", [True, False])
def test_fix_text_formatting_keeps_lines_with_and_without_the_text_libraries(monkeypatch, libs_available):
    if libs_available and not TEXT_LIBS_AVAILABLE:
        pytest.skip("optional text libraries are not installed")
    monkeypatch.setattr("utils.text_utils.TEXT_LIBS_AVAILABLE", libs_available)
    text = (
        "Pi is 3.14, see example.com at 10:30.\n\n"
        "* one\n* two\n\n"
        "```python\ndef f(a, b):\n    return a.b\n```"
    )
    assert fix_text_formatting(text) == text
    assert fix_text_formatting("-item\n** bold ** text") == "- item\n**bold** text"
