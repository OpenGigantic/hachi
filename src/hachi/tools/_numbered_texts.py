"""Read texts that differ in one number, such as ``Week 2`` and ``Week 10``.

Letter by letter, ``Week 10`` is below ``Week 2``, and ``Q4 2023`` is above ``Q1 2024``.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING

from hachi.tools._amounts import is_amount

if TYPE_CHECKING:
    from collections.abc import Iterable

_NUMBER = re.compile(r"[0-9]+")
_ONE_NUMBER = re.compile(r"(?P<before>[^0-9]*)[0-9]{1,15}[^0-9]*")
_IS_BELOW_ZERO = re.compile(r"(?:^|[\s(])[-+\u2212]$")
_SCORE = re.compile(r"(?P<reached>0|[1-9][0-9]*)/(?P<highest>[0-9]+)")
_YEAR = r"(?P<year>(?:19|20)[0-9]{2}|(?<![0-9])[0-9]{2})"
_PART = (
    r"(?P<quarter>q|qtr|quarter|quartal)|(?P<half>h|half|hj|halbjahr)|"
    r"(?P<week>w|wk|week|kw|cw|woche)"
)
_PERIOD = re.compile(
    rf"(?:{_PART})\.?[-\s]?(?P<number>[0-9]{{1,2}})(?:\s*[-/,'\u2019]\s*|\s+){_YEAR}",
    re.IGNORECASE,
)
_NUMBER_FIRST = re.compile(
    rf"(?P<number>[0-9]{{1,2}})\.?\s?(?:{_PART})(?:\s*[-/,'\u2019]\s*|\s*){_YEAR}", re.IGNORECASE
)
_YEAR_FIRST = re.compile(
    rf"{_YEAR}[-/\s]*(?:{_PART})\.?[-\s]?(?P<number>[0-9]{{1,2}})", re.IGNORECASE
)
_FORMS = (_PERIOD, _NUMBER_FIRST, _YEAR_FIRST)
_LAST = {"quarter": 4, "half": 2, "week": 53}  # The highest number of each part of a year.
_DIGITS_OF_A_YEAR = 4


def read_period(text: str) -> tuple[str, int, int] | None:
    """Return the kind, the year, and the number of a part of a year, or None for other texts.

    ``Q4 2023`` is the quarter 4 of 2023, and ``KW 10/2024`` the week 10 of 2024. Only a quarter can
    have a short year, because ``2h50`` is a time, and ``W 10-24`` can be anything.
    """
    found = next(filter(None, (form.fullmatch(text) for form in _FORMS)), None)
    if not found:
        return None
    kind = next(name for name in _LAST if found[name])
    year, number = int(found["year"]), int(found["number"])
    is_short = len(found["year"]) < _DIGITS_OF_A_YEAR
    if not 0 < number <= _LAST[kind] or (is_short and kind != "quarter"):
        return None
    return kind, year, number


@lru_cache(maxsize=50_000)
def read_shape(text: str) -> str:
    """Return what a text has in common with those that only differ from it in their number.

    It is ``Week 0`` for ``Week 10``, ``0/20`` for the score ``9/20``, and ``quarter`` for
    ``Q4 2023``. It is empty for amounts, decimals, and all else whose order isn't clear.
    """
    if is_amount(text):
        return ""
    if period := read_period(text):
        return period[0]
    if score := _SCORE.fullmatch(text):
        return f"0/{score['highest']}" if int(score["reached"]) <= int(score["highest"]) else ""
    found = _ONE_NUMBER.fullmatch(text)
    if not found or _IS_BELOW_ZERO.search(found["before"]):
        return ""
    return _NUMBER.sub("0", text) if "#" in text or any(map(str.isalpha, text)) else ""


def find_shape(texts: Iterable[str]) -> str:
    """Return the shape of the texts with a number if all have the same, or an empty text.

    At least half of the texts need a number. The others can be words such as ``Holiday``. If all
    numbers have equally many digits, their letters are in the right order, so nothing is returned.
    """
    texts = list(texts)
    numbered = [text for text in texts if _NUMBER.search(text)]
    shapes = set(map(read_shape, numbered))
    if len(shapes) != 1 or 2 * len(numbered) < len(texts):
        return ""
    shape = shapes.pop()
    return shape if shape in _LAST or len(set(map(len, numbered))) > 1 else ""
