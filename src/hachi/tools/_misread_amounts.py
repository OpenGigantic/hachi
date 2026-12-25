"""Tell what SQLite makes of the text of an amount, such as ``1,200.50`` and ``(300)``.

It reads a text up to the first sign that is no part of a number, and it sorts texts by letters.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._amounts import is_amount, read_amount, read_unit
from hachi.tools._file_table import THOUSANDS
from hachi.tools._units import find_unit

if TYPE_CHECKING:
    from collections.abc import Collection

    from hachi.tools._units import Unit

_READ_AS_IT_IS = re.compile(r"[-+]?(?P<number>[0-9]+(?:\.[0-9]+)?)\s*[^-0-9.,'()]*")
_FIRST_NUMBER = re.compile(r"[-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")
_DECIMALS = re.compile(r"[.,](?![0-9]{3}(?![0-9]))[0-9]+(?=[^0-9]*$)")
_IS_BELOW_ZERO = re.compile(r"[-\u2212(][^0-9]*[0-9]|[0-9]\s?[-\u2212]$")
_TELLS_APART = re.compile(
    r"\b(?:case|iif|like|glob|instr|substr|substring)\b|-\s*\(?(?:cast|replace)\b", re.IGNORECASE
)
_TEXTS_TO_LOOK_FOR = re.compile(
    r"(?:\b(?:like|glob)\b|[=<>]|\bin\s*\(|\binstr\s*\([^()]*,)\s*'([^']*)'", re.IGNORECASE
)
_SORTS_OUT_UNITS = re.compile(
    r"(?:\bwhen|\bcase|\biif\s*\(|\bfilter\s*\(\s*where)\s*\(?\s*unit_of\s*\(", re.IGNORECASE
)
_UNITS_ASKED_FOR = re.compile(
    r"\bunit_of\s*\([^()]*\)\s*(?:==?|\bis\b|\blike\b|\bin\s*\()\s*((?:'[^']*'[\s,]*)+)",
    re.IGNORECASE,
)
_NEW_NAME_OF_A_UNIT = re.compile(
    r"\bunit_of\s*\([^()]*\)\s*(?:as\s+)?(?!from\b)(\w+)", re.IGNORECASE
)
_GROUPS_OR_SORTS = re.compile(
    r"\b(?:group|order|partition)\s+by\b(.*?)(?=\b(?:having|order|limit|union|select)\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_SUMS_UP = re.compile(r"\b(?:sum|avg|total|min|max)\s*\(|\border\s+by\b", re.IGNORECASE)


def is_misread(cell: str) -> bool:
    """Return whether SQLite reads another number in the text of an amount."""
    if not is_amount(cell):
        return False
    found = _READ_AS_IT_IS.fullmatch(cell)
    return not found or bool(THOUSANDS.fullmatch(found["number"]))


def holds_a_number(cell: str) -> bool:
    """Return whether a text is an amount, and not a version such as 1.10.0."""
    return read_amount(cell, ".") is not None or read_amount(cell, ",") is not None


def read_like_sqlite(text: str) -> float:
    """Return the number that SQLite reads in a text: up to the first sign that is no part."""
    found = _FIRST_NUMBER.match(text)
    return float(found[0]) if found else 0.0


def read_shape(cell: str) -> str:
    """Return how an amount is written. Texts of one shape sort like their numbers.

    Below zero, that is the other way round, so each of those has a shape of its own.
    """
    return cell if _IS_BELOW_ZERO.search(cell) else re.sub("[0-9]", "0", _DECIMALS.sub("", cell))


def minds_the_sign(sql: str, amount: str) -> bool:
    """Return whether a question sees itself to the sign of an amount that was paid.

    For ``(300)``, it looks for the bracket and makes the number a negative one there. Without
    that, a payment without its brackets counts as money that came in.
    """
    marks = [mark for mark in ("(", "-") if mark in amount]
    mark = "dr" if read_unit(amount).upper() == "DR" else (*marks, amount[0])[0]
    is_named = any(mark in text.lower() for text in re.findall("'[^']*'", sql))
    return "abs(" in sql.lower() or (is_named and bool(_TELLS_APART.search(sql)))


def tells_units_apart(sql: str, units: Collection[Unit]) -> bool:
    """Return whether a question looks for one of some units, for example with ``LIKE '%kg'``."""
    texts = _TEXTS_TO_LOOK_FOR.findall(sql)
    return keeps_units_apart(sql) or any(find_unit(text.strip("% ")) in units for text in texts)


def keeps_units_apart(sql: str) -> bool:
    """Return whether a question sees itself to the units of the amounts, with ``unit_of``.

    It asks for one of them, groups or sorts by it, or only shows it in each row. A sum over
    several is found by :func:`~hachi.tools._unit_sums.find_mixed_sum`.
    """
    if "unit_of" not in sql.lower():
        return False
    names = ["unit_of", *_NEW_NAME_OF_A_UNIT.findall(sql)]
    is_named = re.compile(rf"\b(?:{'|'.join(names)})\b", re.IGNORECASE)
    if _SORTS_OUT_UNITS.search(sql) or not _SUMS_UP.search(sql):
        return True
    asked = {text for part in _UNITS_ASKED_FOR.findall(sql) for text in re.findall("'[^']*'", part)}
    return len(asked) == 1 or any(is_named.search(part) for part in _GROUPS_OR_SORTS.findall(sql))
