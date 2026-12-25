"""Find sums over amounts with different units, such as euros and dollars.

Whether a question keeps them apart can't be told from its words: ``unit_of(x) <> '$'`` leaves
two of three currencies. So the question runs once more, and each sum notes the units of the
amounts that it gets.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from functools import partial
from itertools import pairwise
from typing import TYPE_CHECKING

from hachi.tools._amounts import is_amount
from hachi.tools._select_items import WORD
from hachi.tools._units import describe_mix, find_unit

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.tools._amounts import AmountReader, Value
    from hachi.tools._units import Unit

_SUMS = frozenset({"sum", "avg", "total", "min", "max"})
_DECIMAL_SIGNS = frozenset({"'.'", "','"})
_JOINS = re.compile(r"\bjoin\b", re.IGNORECASE)  # With a table of rates.
_CHOOSES = re.compile(
    r"\bcase\b.*?\bend\b|\biif\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)",
    re.IGNORECASE | re.DOTALL,
)
_QUOTED = re.compile(r"'([^']*)'")
_MOST_ROUNDED = 1.01  # ROUND(price * 1.1, 2) isn't exactly 1.1 times as much.
_ASKS_IF_MISSING = re.compile(r"(?:is (?:not )?null|isnull|notnull|not null)\b")


@dataclass(frozen=True, slots=True)
class _Read:
    """A ``to_number`` that keeps the unit of an amount, with the place of the word."""

    start: int
    column: str  # Empty if it reads something else than a column.
    is_only_looked_for: bool  # Whether the question asks only if there is a number.
    sign: str | None  # What it says about the sign before the decimals.


@dataclass(frozen=True, slots=True)
class _Call:
    """A sum in a question: its function, where that begins, and its brackets."""

    function: str
    start: int
    first: int
    last: int


def only_adds_up(sql: str) -> bool:
    """Return whether each amount that a question makes a number goes right into a sum.

    One that it only counts, or asks whether it is missing, can have any unit.
    """
    words = _read_words(sql)
    sums, reads = _find_sums(words), _find_reads(words)
    return bool(reads) and all(
        read.is_only_looked_for
        or (read.column and any(each.first < read.start < each.last for each in sums))
        for read in reads
    )


def find_mixed_sum(db: sqlite3.Connection, sql: str, reader: AmountReader) -> str:
    """Return what to change if a sum gets amounts with different units, or an empty text.

    Args:
        db: The database with the tables.
        sql: The question.
        reader: What reads the amounts.
    """
    if not reader.has_mixes:
        return ""
    words = _read_words(sql)
    reads = [read for read in _find_reads(words) if not read.is_only_looked_for]
    parts, done = [], 0
    for each in _find_sums(words):
        inside = (read.column for read in reads if each.first < read.start < each.last)
        if column := next(inside, ""):
            parts += [sql[done : each.start], f"sum_of_one_unit('{each.function}', {column}, "]
            done = each.first + 1
    if not parts:
        return ""
    mistakes: list[str] = []
    sign = next((read.sign for read in reads if read.sign), None)
    make = partial(_Sum, reader, mistakes, sign, _read_conditions(sql))
    db.create_window_function("sum_of_one_unit", 3, make)  # type: ignore[arg-type]
    try:
        for _row in db.execute("".join([*parts, sql[done:]])):
            pass
    except sqlite3.Error:
        return mistakes[0] if mistakes else ""  # The question tells about its own mistake.
    return ""


class _Sum:
    """The sum of one group or window, for SQLite."""

    def __init__(
        self, reader: AmountReader, mistakes: list[str], sign: str | None, conversion: str
    ) -> None:
        self._reader = reader
        self._sign = sign
        self._conversion = conversion  # Where the question can give each unit a factor.
        self._mistakes = mistakes
        self._function = ""
        self._units: Counter[Unit] = Counter()
        self._factors: dict[Unit, tuple[float, float]] = {}  # The smallest and the largest.
        self._values: Counter[float] = Counter()

    def step(self, function: str, cell: Value, value: Value) -> None:
        """Add a value that was made of a cell, and end the question at the second unit."""
        self._function = function
        self._count(cell, value, 1)
        units = [unit for unit, count in self._units.items() if count]
        mix = self._reader.find_mix(units[0]) if len(units) > 1 else None
        if mix and not self._is_converted(units):
            self._mistakes.append(describe_mix(*mix, self._sign))
            raise ValueError

    def inverse(self, _function: str, cell: Value, value: Value) -> None:
        """Take a value away that is no longer in the window."""
        self._count(cell, value, -1)

    def _count(self, cell: Value, value: Value, times: int) -> None:
        if not isinstance(value, (int, float)):
            return  # CASE leaves out what isn't meant here.
        self._values[value] += times
        unit = (
            self._reader.find_unit_of(cell) if isinstance(cell, str) and is_amount(cell) else None
        )
        if unit:
            self._units[unit] += times
            if number := self._reader.find_number(str(cell)):
                factor = value / number
                least, most = self._factors.get(unit, (factor, factor))
                self._factors[unit] = min(least, factor), max(most, factor)

    def _is_converted(self, units: Sequence[Unit]) -> bool:
        """Return whether the question gives each unit its own factor, such as 1.1 for ``€``."""
        texts = _QUOTED.findall(self._conversion)
        asked = [text.strip("%* ") for text in texts]
        # In small letters, sek are seconds. LIKE finds Swedish crowns with them, too.
        names_one = any(
            find_unit(each) in units or find_unit(each.upper()) in units for each in asked
        )
        if not names_one and "unit_of" not in self._conversion.lower():
            return False
        spans = sorted(self._factors.get(unit, (0.0, 0.0)) for unit in units)
        is_constant = all(0 < most <= least * _MOST_ROUNDED for least, most in spans)
        return is_constant and all(one[1] < other[0] for one, other in pairwise(spans))

    def value(self) -> Value:
        """Return the result for the values so far."""
        values = list(self._values.elements())
        if not values:
            return None
        if self._function in ("min", "max"):
            return min(values) if self._function == "min" else max(values)
        return sum(values) / (len(values) if self._function == "avg" else 1)

    finalize = value


def _read_conditions(sql: str) -> str:
    """Return the parts of a question that can give each unit its own factor.

    A tax for each country is in a ``CASE``, too, so what is in ``WHERE`` doesn't count.
    """
    return sql if _JOINS.search(sql) else " ".join(_CHOOSES.findall(sql))


def _read_words(sql: str) -> list[re.Match[str]]:
    return [found for found in WORD.finditer(sql) if not found[0].startswith(("--", "/*"))]


def _find_sums(words: Sequence[re.Match[str]]) -> list[_Call]:
    """Return each sum that isn't inside another one."""
    sums: list[_Call] = []
    for number, (name, bracket) in enumerate(pairwise(words)):
        is_inside = bool(sums) and name.start() < sums[-1].last
        if name[0].lower() not in _SUMS or bracket[0] != "(" or is_inside:
            continue
        depth = 0
        for word in words[number + 1 :]:
            depth += (word[0] == "(") - (word[0] == ")")
            if depth == 1 and word[0] == ",":
                break  # MAX(a, b) compares the values of one row.
            if not depth:
                call = _Call(name[0].lower(), name.start(), bracket.start(), word.start())
                sums.append(call)
                break
    return sums


def _find_reads(words: Sequence[re.Match[str]]) -> list[_Read]:
    """Return each ``to_number``, but not one that converts the amounts to one unit."""
    texts = [*(word[0].lower() for word in words), "", ""]
    reads = []
    for number, text in enumerate(texts):
        if text != "to_number" or texts[number + 1] != "(":
            continue
        last = number + 2
        while texts[last + 1] == ".":
            last += 2
        column = "".join(word[0] for word in words[number + 2 : last + 1])
        end = last + 1
        ways = []
        while texts[end] == "," and texts[end + 2 : end + 3] in ([")"], [","]):
            ways.append(texts[end + 1])
            end += 2
        if not _DECIMAL_SIGNS.issuperset(ways):
            continue
        is_only_looked_for = _is_only_looked_for(texts, number, end)
        column = column if texts[end] == ")" else ""
        sign = ways[0].strip("'") if ways else None
        reads.append(_Read(words[number].start(), column, is_only_looked_for, sign))
    return reads


def _is_only_looked_for(texts: Sequence[str], start: int, end: int) -> bool:
    """Return whether a question only counts a value, or asks whether it is missing.

    Args:
        texts: The words of the question.
        start: The place of the ``to_number`` that gives the value.
        end: The place of the bracket behind it.
    """
    is_counted = texts[max(start - 2, 0) : start] == ["count", "("] and texts[end + 1] == ")"
    behind = " ".join(texts[end + 1 : end + 4])
    return texts[end] == ")" and (is_counted or bool(_ASKS_IF_MISSING.match(behind)))
