"""Find sums over amounts with different units, such as euros and dollars.

Whether a question keeps them apart can't be told from its words: ``unit_of(x) <> '$'`` leaves
two of three currencies. So the question runs once more, and each sum notes the units of the
amounts that it gets. If a sum is in hours for one group and in minutes for another one, nobody
sees that in the answer, so these groups are compared, too. So are two sums over one column, such
as one for each year.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from functools import partial
from itertools import pairwise
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._amounts import is_amount
from hachi.tools._select_items import WORD, find_passed_on, unquote
from hachi.tools._units import are_of_one_kind, describe_mix, find_unit

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from hachi.tools._amounts import AmountReader, Value
    from hachi.tools._units import Unit

    _Factors = dict[Unit, tuple[float, float]]  # The smallest and the largest one of each unit.

_SUMS = frozenset({"sum", "avg", "total", "min", "max"})
_BEFORE_THE_VALUE = frozenset({"distinct", "all"})
_DECIMAL_SIGNS = frozenset({"'.'", "','"})
_JOINS = re.compile(r"\bjoin\b", re.IGNORECASE)  # With a table of rates.
_CHOOSES = re.compile(
    r"\bcase\b.*?\bend\b|\biif\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)",
    re.IGNORECASE | re.DOTALL,
)
_QUOTED = re.compile(r"'([^']*)'")
_MOST_ROUNDED = 1.01  # ROUND(price * 1.1, 2) isn't exactly 1.1 times as much.
_HIDES_THE_UNIT = (  # Around a column, or behind it.
    r"\b(?:to_number|count)\s*\(\s*(?:distinct\s+)?{0}|{0}\s*(?:is\s+(?:not\s+)?null\b|(?:<>|!=)\s*'')"
)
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
    """A sum in a question: its function, where that begins, and its brackets.

    Attributes:
        function: The function, with ``distinct`` behind it if each value counts once.
        start: Where the function begins.
        first: Where its bracket begins.
        value: Where the value in it begins, behind a ``DISTINCT``.
        last: Where its bracket ends.
    """

    function: str
    start: int
    first: int
    value: int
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
    origins = _find_origins(sql)
    groups: dict[str, _Factors] = {}
    for each in _find_sums(words):
        inside = (read.column for read in reads if each.first < read.start < each.last)
        if column := next(inside, ""):
            name = unquote(column.rpartition(".")[2].strip()).lower()
            origin = origins.get(name, name)
            if origin not in groups and not _shows_units(sql, origin, origins):
                groups[origin] = {}
            place = list(groups).index(origin) if origin in groups else -1
            call = f"sum_of_one_unit({place}, '{each.function}', {column}, "
            parts += [sql[done : each.start], call]
            done = each.value
    if not parts:
        return ""
    mistakes: list[str] = []
    sign = next((read.sign for read in reads if read.sign), None)
    make = partial(
        _Sum, reader, mistakes, sign, _Question(_read_conditions(sql), [*groups.values()])
    )
    db.create_window_function("sum_of_one_unit", 4, make)  # type: ignore[arg-type]
    try:
        for _row in db.execute("".join([*parts, sql[done:]])):
            pass
    except sqlite3.Error:
        return mistakes[0] if mistakes else ""  # The question tells about its own mistake.
    return ""


def _find_origins(sql: str) -> dict[str, str]:
    """Return the column behind each new name that an inner ``SELECT`` gives to one."""
    given = {new: name for name, new in find_passed_on(sql).values() if new != name}
    origins = dict(given)
    for _ in given:  # Each inner one can give it another name.
        origins = {new: given.get(name, name) for new, name in origins.items()}
    return origins


def _shows_units(sql: str, column: str, origins: Mapping[str, str]) -> bool:
    """Return whether a question also reads the cells themselves, as in ``GROUP BY unit_of(x)``.

    An inner ``SELECT`` that only passes a column on shows nothing.
    """
    for start, end in find_passed_on(sql):
        sql = sql[:start] + " " * (end - start) + sql[end:]
    names = [column, *(new for new, origin in origins.items() if origin == column)]
    for name in map(write_pattern, names):
        rest = re.sub(_HIDES_THE_UNIT.format(name), " ", sql, flags=re.IGNORECASE)
        if re.search(name, rest):
            return True
    return False


@dataclass(frozen=True, slots=True)
class _Question:
    """What the sums of a question have in common.

    Attributes:
        conversion: Where the question can give each unit a factor.
        groups: For each column, the factors in all groups, unless the answer shows the units.
    """

    conversion: str
    groups: list[_Factors]


class _Sum:
    """The sum of one group or window, for SQLite."""

    def __init__(
        self, reader: AmountReader, mistakes: list[str], sign: str | None, question: _Question
    ) -> None:
        self._reader = reader
        self._sign = sign
        self._question = question
        self._mistakes = mistakes
        self._function = ""
        self._units: Counter[Unit] = Counter()
        self._factors: _Factors = {}
        self._values: Counter[float] = Counter()

    def step(self, place: int, function: str, cell: Value, value: Value) -> None:
        """Add a value that was made of a cell, and end the question at the second unit."""
        self._function = function
        unit = self._count(cell, value, 1)
        self._compare([unit for unit, count in self._units.items() if count], self._factors)
        if place >= 0 and unit in self._factors:
            groups = self._question.groups[place]
            least, most = groups.get(unit, self._factors[unit])
            own = self._factors[unit]
            groups[unit] = min(least, own[0]), max(most, own[1])
            self._compare([each for each in groups if are_of_one_kind((each, unit))], groups)

    def _compare(self, units: Sequence[Unit], factors: Mapping[Unit, tuple[float, float]]) -> None:
        mix = self._reader.find_mix(units[0]) if len(units) > 1 else None
        if mix and not self._is_converted(units, factors):
            self._mistakes.append(describe_mix(*mix, self._sign))
            raise ValueError

    def inverse(self, _place: int, _function: str, cell: Value, value: Value) -> None:
        """Take a value away that is no longer in the window."""
        self._count(cell, value, -1)

    def _count(self, cell: Value, value: Value, times: int) -> Unit | None:
        if not isinstance(value, (int, float)):
            return None  # CASE leaves out what isn't meant here.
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
        return unit

    def _is_converted(
        self, units: Sequence[Unit], factors: Mapping[Unit, tuple[float, float]]
    ) -> bool:
        """Return whether the question gives each unit its own factor, such as 1.1 for ``€``."""
        spans = [factors.get(unit, (0.0, 0.0)) for unit in units]
        is_constant = all(0 < most <= least * _MOST_ROUNDED for least, most in spans)
        if is_constant and are_of_one_kind(units):  # Then its size tells whether it fits.
            sizes = [least / unit.size for unit, (least, _most) in zip(units, spans, strict=True)]
            if max(sizes) <= min(sizes) * _MOST_ROUNDED:
                return True
        texts = _QUOTED.findall(self._question.conversion)
        asked = [text.strip("%* ") for text in texts]
        # In small letters, sek are seconds. LIKE finds Swedish crowns with them, too.
        names_one = any(
            find_unit(each) in units or find_unit(each.upper()) in units for each in asked
        )
        if not names_one and "unit_of" not in self._question.conversion.lower():
            return False
        return is_constant and all(one[1] < other[0] for one, other in pairwise(sorted(spans)))

    def value(self) -> Value:
        """Return the result for the values so far."""
        function, _, is_distinct = self._function.partition(" ")
        values = list(self._values if is_distinct else self._values.elements())
        if not values:
            return None
        if function in ("min", "max"):
            return min(values) if function == "min" else max(values)
        return sum(values) / (len(values) if function == "avg" else 1)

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
        depth, value = 0, words[number + 2 : number + 3]
        word_before = value[0][0].lower() if value else ""
        if word_before in _BEFORE_THE_VALUE:
            value = words[number + 3 : number + 4]
        for word in words[number + 1 :]:
            depth += (word[0] == "(") - (word[0] == ")")
            if depth == 1 and word[0] == ",":
                break  # MAX(a, b) compares the values of one row.
            if not depth:
                function = name[0].lower() + (" distinct" if word_before == "distinct" else "")
                places = name.start(), bracket.start(), value[0].start(), word.start()
                sums.append(_Call(function, *places))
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
