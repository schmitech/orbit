"""Read the figures in an answer: how much, in which unit, under which name.

`answer_contains` has to tell "Total $1,000,000, weighted $400,000" from the
same two amounts swapped, and a 25% churn probability from the 25 in cus_0025.
A set of bare numbers cannot, so each figure is read with its unit, with the
precision it was written to and, where a case labels its values, with the name
the answer gives it.

Reading names out of prose is guesswork at the edges. Only a figure that is
clearly given ANOTHER value's name is turned down; one whose name cannot be
read still counts as stated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise

ABSENT, MISNAMED, UNNAMED, STATED = "absent", "misnamed", "unnamed", "stated"
_RANK = (ABSENT, MISNAMED, UNNAMED, STATED)

# "$1M" for $1,007,966 is a fair rounding; for $1,400,000 it is not. 5% is the
# most that rounding to two significant digits can move a figure.
_MAX_ROUNDING = Decimal("0.05")

_SCALES = {"k": 10**3, "thousand": 10**3, "m": 10**6, "mm": 10**6, "mn": 10**6, "million": 10**6}
_SCALES |= {"b": 10**9, "bn": 10**9, "billion": 10**9}
_CURRENCIES = {"usd": "$", "dollars": "$", "eur": "€", "gbp": "£"}

_FIGURE_RE = re.compile(
    r"""
    (?<![A-Za-z0-9]) (?<![A-Za-z0-9][_-]) (?<!\d[.,–])   # not inside cus_0025, Q3, 2.4.1 or 20-25
    (?P<sign>[-−])?
    (?P<currency>(?:US)?\$|[€£]|(?:USD|EUR|GBP)(?=\s?\d))?\s?
    (?P<number>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?!\d|,\d)
    (?:\s?(?P<scale>thousand|million|billion|mm|mn|bn|[kmb])\b)?
    (?P<percent>\s?(?:%|(?:percent|per\ cent|pct)\b))?
    (?:\s?(?P<code>USD|EUR|GBP|dollars)\b)?
    (?P<suffix>[A-Za-z]+)?
    """,
    re.VERBOSE | re.IGNORECASE,
)

# Digits that are not figures: dates and the numbers of a numbered list.
_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b\.?"
)
_NOT_FIGURES_RE = re.compile(
    rf"\b\d{{4}}-\d\d-\d\d(?:T[\d:.]+Z?)?|\b\d{{1,2}}/\d{{1,2}}/\d{{2,4}}\b"
    rf"|\b{_MONTH}\s\d{{1,2}}(?:st|nd|rd|th)?\b(?![%\d]|[.,]\d)(?:,?\s\d{{4}}\b)?"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s{_MONTH}(?:\s\d{{4}}\b)?(?![A-Za-z])"
    rf"|^\s*\d+[.)](?=\s)",
    re.MULTILINE,
)

# "Utilization (%): 42" gives the unit with the name instead of the number.
_PERCENT_NAME = r"(?<!\d)(?<!\d\s)(?:%|percent|pct)"
_PERCENT_BEFORE_RE = re.compile(_PERCENT_NAME + r"[)\]\"']*\s*[:=]\s*$", re.IGNORECASE)
_PERCENT_HEADER_RE = re.compile(_PERCENT_NAME + r"\b|\(%\)|^%", re.IGNORECASE)

_SENTENCE_RE = re.compile(r"[^\n;]+?(?:[.!?](?=\s)|(?=[\n;])|$)")
# Words after which a figure no longer belongs to the name before it, or a name
# to the figure before it: "the weighted pipeline is well below the $1,000,000".
_BREAK_RE = re.compile(
    r",|\b(?:and|but|while|whereas|with|versus|vs|against|than|from|by|because|due|given"
    r"|below|under|above|over|before|half)\b",
    re.IGNORECASE,
)
_JOIN = r"(?:,|/|&|and|, and)"
_NAMES_JOINED_RE = re.compile(rf"\s*(?:\w+\s*)?{_JOIN}\s*", re.IGNORECASE)  # "total [pipeline] and weighted"
_FIGURES_JOINED_RE = re.compile(rf"\s*{_JOIN}\s*", re.IGNORECASE)
_MAX_WORDS_TO_NAME_AFTER = 3


@dataclass(frozen=True)
class Figure:
    amount: Decimal
    step: Decimal  # what the last digit written is worth: 100,000 in "$1.0M"
    unit: str  # "$", "€", "£", "%", another suffix such as "h", or "" when bare
    start: int = 0
    end: int = 0


def _figure(match: re.Match[str]) -> Figure | None:
    currency, code = (match["currency"] or "").lower(), (match["code"] or "").lower()
    scale, suffix = match["scale"] or "", (match["suffix"] or "").lower()
    money = _CURRENCIES.get(currency) or currency[-1:] or _CURRENCIES.get(code, "")
    if suffix in {"st", "nd", "rd", "th"}:
        return None
    if scale in {"m", "b"} and not money:
        scale, suffix = "", scale  # "30m" is minutes or metres, not 30 million
    factor = _SCALES.get(scale.lower(), 1)
    number = Decimal(match["number"].replace(",", ""))
    return Figure(
        amount=(-number if match["sign"] else number) * factor,
        step=Decimal(1).scaleb(number.as_tuple().exponent) * factor,
        unit="%" if match["percent"] else money or suffix,
        start=match.start("number"),
        end=match.end(),
    )


def parse_figure(value: object) -> Figure | None:
    """The figure an expected value consists of, or None when it is text."""
    match = _FIGURE_RE.fullmatch(str(value).strip())
    return _figure(match) if match else None


def read_figures(text: str, header: str = "") -> list[Figure]:
    """Every figure in the text. `header` is the row or column title above it."""
    figures = []
    for match in _FIGURE_RE.finditer(text):
        figure = _figure(match)
        if figure is None:
            continue
        titled = _PERCENT_HEADER_RE.search(header) or _PERCENT_BEFORE_RE.search(text[: match.start()])
        if not figure.unit and titled:
            figure = Figure(figure.amount, figure.step, "%", figure.start, figure.end)
        figures.append(figure)
    return figures


def same_figure(written: Figure, expected: Figure) -> bool:
    """Is `written` the expected figure, exactly or fairly rounded?"""
    # "1007966" may stand for $1,007,966, but "42" does not say 42%.
    bare_amount = not written.unit and expected.unit != "%"
    if expected.unit and written.unit != expected.unit and not bare_amount:
        return False
    off = abs(written.amount - expected.amount)
    return off <= written.step / 2 and off <= abs(expected.amount) * _MAX_ROUNDING


# --------------------------------------------------------------------- naming


class Labels:
    """The names of the values in one check, each a phrase or a list of them."""

    def __init__(self, labels: list[str | list[str] | None]):
        self.owner: dict[str, int] = {}
        for index, phrases in enumerate(labels):
            for phrase in [phrases] if isinstance(phrases, str) else phrases or []:
                key = " ".join(phrase.lower().split())
                if self.owner.setdefault(key, index) != index:
                    raise ValueError(f"label {phrase!r} is given to two values")
        # Longest first, so "total weighted" is not read as "total".
        phrases = sorted(self.owner, key=len, reverse=True)
        options = "|".join(r"\s+".join(map(re.escape, phrase.split())) for phrase in phrases)
        self._regex = re.compile(rf"\b(?:{options})\b", re.IGNORECASE) if phrases else None

    def find(self, text: str) -> list[tuple[int, int, int]]:
        """(start, end, index of the value) for each name in the text."""
        if self._regex is None:
            return []
        return [
            (m.start(), m.end(), self.owner[" ".join(m.group().lower().split())]) for m in self._regex.finditer(text)
        ]

    def only(self, text: str) -> int | None:
        found = {index for _, _, index in self.find(text)}
        return found.pop() if len(found) == 1 else None


def _names_after(gap: str, rest: str) -> bool:
    """May a name that follows a figure belong to it? '$400,000 (weighted)' yes."""
    if _BREAK_RE.search(gap) or re.search(r"[:)]", gap) or len(gap.split()) > _MAX_WORDS_TO_NAME_AFTER:
        return False
    return "(" not in gap or not read_figures(rest.split(")")[0])


def _name_figures(sentence: str, figures: list[Figure], labels: Labels) -> list[int | None]:
    """Which value's name each figure carries, None where that is unclear."""
    names = labels.find(sentence)
    if not names or not figures:
        return [None] * len(figures)

    # "Total and weighted pipeline are $X and $Y": two lists, paired in order.
    if (
        len(names) == len(figures) > 1
        and names[-1][1] <= figures[0].start
        and len({figure.unit for figure in figures}) == 1
        and all(_NAMES_JOINED_RE.fullmatch(sentence[a[1] : b[0]]) for a, b in pairwise(names))
        and all(_FIGURES_JOINED_RE.fullmatch(sentence[a.end : b.start].rstrip("$€£")) for a, b in pairwise(figures))
    ):
        return [index for _, _, index in names]

    before: list[tuple[int, int, int] | None] = []
    after: list[tuple[int, int, int] | None] = []
    for position, figure in enumerate(figures):
        floor = figures[position - 1].end if position else 0
        ceiling = figures[position + 1].start if position + 1 < len(figures) else len(sentence)
        left = [n for n in names if floor <= n[0] and n[1] <= figure.start]
        left = [n for n in left if not _BREAK_RE.search(sentence[n[1] : figure.start])]
        right = [n for n in names if figure.end <= n[0] and n[1] <= ceiling]
        right = [n for n in right if _names_after(sentence[figure.end : n[0]], sentence[n[0] :])]
        # Two different names side by side say nothing certain.
        before.append(left[-1] if len({n[2] for n in left}) == 1 else None)
        after.append(right[0] if len({n[2] for n in right}) == 1 else None)

    # A name between two figures belongs to one of them. If only one has no
    # other name, it is that one's; if neither has another, it is unclear.
    options = [{n for n in pair if n} for pair in zip(before, after)]
    changed = True
    while changed:
        changed = False
        for i, mine in enumerate(options):
            for j, theirs in enumerate(options):
                if i != j and len(mine) == 1 and mine < theirs:
                    theirs -= mine
                    changed = True
    claimed = [next(iter(names_)) if len(names_) == 1 else None for names_ in options]
    return [name[2] if name and claimed.count(name) == 1 else None for name in claimed]


@dataclass(frozen=True)
class _Passage:
    """A piece of the answer read on its own: a line of prose or a table cell."""

    text: str
    header: str = ""
    name: int | None = None  # the name given by the table around it


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _passages(answer: str, labels: Labels) -> list[_Passage]:
    lines = answer.split("\n")
    passages: list[_Passage] = []
    columns: list[str] = []
    for number, line in enumerate(lines):
        if not line.strip().startswith("|"):
            columns = []
            passages += [_Passage(part) for part in line.split("|")]
            continue
        following = lines[number + 1] if number + 1 < len(lines) else ""
        if "-" in following and re.fullmatch(r"[\s|:-]+", following):
            columns = _cells(line)
        cells = _cells(line)
        by_column = len({labels.only(title) for title in columns} - {None}) > 1
        for position, cell in enumerate(cells):
            column = columns[position] if position < len(columns) else ""
            row = cells[0] if position else ""
            column_name, row_name = labels.only(column), labels.only(row)
            if by_column or row_name is None:
                name = column_name
            else:  # one titled column over titled rows: trust them only if they agree
                name = row_name if column_name in (None, row_name) else None
            passages.append(_Passage(cell, f"{column}\n{row}", name))
    return passages


def read_statement(answer: str, expected: list[Figure | None], labels: Labels) -> list[str]:
    """For each expected figure: STATED, UNNAMED, MISNAMED or ABSENT.

    `expected` is parallel to the labels; text values are None and stay ABSENT.
    """
    results = [ABSENT] * len(expected)
    answer = _NOT_FIGURES_RE.sub(" ", answer)
    for passage in _passages(answer, labels):
        for match in _SENTENCE_RE.finditer(passage.text):
            sentence = match.group()
            # Bare numbers such as a deal count matter only if one is expected.
            figures = [
                f
                for f in read_figures(sentence, passage.header)
                if f.unit or any(e and same_figure(f, e) for e in expected)
            ]
            names = _name_figures(sentence, figures, labels)
            mentioned = {index for _, _, index in labels.find(sentence)}
            for figure, name in zip(figures, names):
                name = passage.name if name is None and not mentioned else name
                for index, value in enumerate(expected):
                    if value is None or not same_figure(figure, value):
                        continue
                    if name == index:
                        result = STATED
                    elif name is None or (index in mentioned and index not in names):
                        result = UNNAMED  # its own name is there, but not attached to anything
                    else:
                        result = MISNAMED
                    results[index] = max(results[index], result, key=_RANK.index)
    return results
