"""Find divisions of whole numbers that lose what is behind the point.

For SQLite, ``3 / 4`` is 0. So the question also runs with ``3 * 1.0 / 4``. If both answers are the
same, nothing was lost.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from hachi.tools._table_questions import Finding

_LOST = (
    "A division of two whole numbers drops the rest, so 1 / 2 is 0, and that changes the answer "
    "here. Multiply by 1.0 before you divide, as in a * 1.0 / b. If you do want whole numbers, "
    "write CAST(a / b AS INTEGER)."
)
_DIVISION = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/|(?P<sign>/)",
    re.DOTALL,
)
# 90 / 60 is the hours beside 90 % 60, and 1987 / 10 * 10 is a decade.
_WANTS_WHOLE_NUMBERS = re.compile(r"%|/\s*([0-9]+)\s*\)*\s*\*\s*\1\b")
_CAST = re.compile(r"\bcast\s*\(", re.IGNORECASE)
_TO_WHOLE = re.compile(r"\bas\s+int\w*\s*$", re.IGNORECASE)


def find_dropped_rests(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a division loses decimals that change the answer.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long the second answer can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    code = _DIVISION.sub(lambda found: "/" if found["sign"] else "''", finding.sql)
    if "/" not in code or _wants_whole_numbers(code) or IS_RANDOM.search(code):
        return ""
    limit()
    exact = _DIVISION.sub(lambda found: "*1.0/" if found["sign"] else found[0], finding.sql)
    shown = show_rows(db.execute(finding.sql)), show_rows(db.execute(exact))
    return "" if are_same(*shown, is_ordered="order by" in code.lower()) else _LOST


def _wants_whole_numbers(code: str) -> bool:
    """Return whether a question drops the rest on purpose, as in ``CAST(a / b AS INTEGER)``."""
    if _WANTS_WHOLE_NUMBERS.search(code):
        return True
    return any(
        "/" in inside and _TO_WHOLE.search(inside)
        for inside in (_read_brackets(code, found.end()) for found in _CAST.finditer(code))
    )


def _read_brackets(code: str, start: int) -> str:
    """Return what is between a bracket, which ends at *start*, and the one that closes it."""
    depth = 1
    for place in range(start, len(code)):
        depth += {"(": 1, ")": -1}.get(code[place], 0)
        if not depth:
            return code[start:place]
    return code[start:]
