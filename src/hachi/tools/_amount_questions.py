"""Find the amounts for people, such as 1,200.50, that a question calculates with as texts.

SQLite reads a text up to the first sign that is no part of a number, so 1,200.50 is 1 for it. It
says nothing about that, and the answer looks right.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import suppress
from typing import TYPE_CHECKING

from hachi.tools._file_table import THOUSANDS, is_amount, read_unit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from hachi.tools._file_table import Column

    Value = str | bytes | int | float | None

_ADVICE = (
    "{function}(...) doesn't read an amount such as 1,200 as a number. Remove the separators "
    "first: CAST(REPLACE(..., ',', '') AS REAL) for 1,200.50, or "
    "CAST(REPLACE(REPLACE(..., '.', ''), ',', '.') AS REAL) for 1.200,50."
)
_NOT_NAMES = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
# Behind the bracket of the function is the column itself, or a CASE that chooses it.
_CALCULATES = (
    r"\b(?P<function>sum|avg|total|min|max)\s*\("
    r"(?:\s*(?:distinct\s+)?|[^()]*\b(?:then|else)\s+)"
    r"(?P<value>(?:[\w\"]+\s*\.\s*)?\"?{name}\"?)\s*(?:[-+*/)]|\b(?:end|else|when)\b)"
)
_READ_AS_IT_IS = re.compile(r"[-+]?(?P<number>[0-9]+(?:\.[0-9]+)?)\s*[^-0-9.,'()]*")
_SIDES = frozenset({"CR", "DR"})  # They say whether the amount was paid or received.
_MAYBE_A_CODE = re.compile(r"[-+()0-9\s]*|[0-9]+(?:\.[0-9]+){2,}")


def find_wrong_amounts(db: sqlite3.Connection, sql: str, columns: Iterable[Column]) -> str:
    """Return what to change if *sql* calculates with amounts that SQLite misreads.

    The names in a question don't tell whether a value was made a number before. So the question
    runs once with a look at each value that gets into a calculation.

    Args:
        db: The database with the tables.
        sql: The question.
        columns: The columns of the tables that it reads.
    """
    places: dict[tuple[int, int], str] = {}
    code = _NOT_NAMES.sub(lambda found: "'" + " " * (len(found[0]) - 2) + "'", sql)
    for column in columns:
        if not column.amount or not column.seems_a_number:
            continue
        pattern = _CALCULATES.replace("{name}", re.escape(column.name))
        for found in re.finditer(pattern, code, re.IGNORECASE):
            function = found["function"].upper()
            if function not in ("MIN", "MAX") or column.has_mostly_amounts:
                places[found.span("value")] = function
    for (start, end), function in sorted(places.items(), reverse=True):
        sql = f"{sql[:start]}look_at_{function}({sql[start:end]}){sql[end:]}"
    return _look_at_values(db, sql, set(places.values())) if places else ""


def _look_at_values(db: sqlite3.Connection, sql: str, functions: Iterable[str]) -> str:
    mistakes: list[str] = []

    def _look_for(function: str) -> Callable[[Value], Value]:
        is_wrong = _is_sorted_wrong if function in ("MIN", "MAX") else _is_misread

        def _look(value: Value) -> Value:
            if isinstance(value, str) and is_wrong(value.strip()):
                mistakes.append(_advise(function, value.strip()))
                raise ValueError  # The rest of the question isn't needed.
            return value

        return _look

    for function in functions:
        db.create_function(f"look_at_{function}", 1, _look_for(function))
    with suppress(sqlite3.Error):  # The question itself tells about its own mistakes.
        for _row in db.execute(sql):
            pass
    return mistakes[0] if mistakes else ""


def _advise(function: str, amount: str) -> str:
    advice = _ADVICE.replace("{function}", function)
    unit = read_unit(amount)
    is_before = unit and amount.lstrip("-+(").startswith(unit)
    return f"{advice} Remove '{unit}' in the same way." if is_before else advice


def _is_misread(cell: str) -> bool:
    """Return whether SQLite reads another number in the text of an amount."""
    if not is_amount(cell):
        return False
    found = _READ_AS_IT_IS.fullmatch(cell)
    return not found or bool(THOUSANDS.fullmatch(found["number"])) or read_unit(cell) in _SIDES


def _is_sorted_wrong(cell: str) -> bool:
    """Return whether a text is surely an amount, and no phone number, postal code, or address."""
    return is_amount(cell) and not _MAYBE_A_CODE.fullmatch(cell)
