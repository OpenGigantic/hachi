"""Find groups and joins that fall apart because a file writes one text in two ways.

For SQLite, ``Paris`` and ``paris`` are two cities, so each has its own total, and the one with
the largest total can be the wrong one. The question also runs with one spelling for both.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._file_table import quote, show_name
from hachi.tools._second_answer import IS_RANDOM, are_same, copy_table, copy_the_rest
from hachi.tools._text_functions import write_small

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator

    from hachi.tools._amounts import Value
    from hachi.tools._file_table import Column
    from hachi.tools._second_answer import Change
    from hachi.tools._table_questions import Finding

_ARE_APART = (
    "{name} has the same text in several spellings, such as {one!r} and {other!r}. SQLite takes "
    "them for different ones, and that changes the answer here. Use LOWER({name}) to take them "
    "for the same, or {name} COLLATE BINARY to keep them apart."
)
_PUTS_TOGETHER = re.compile(
    r"\b(?:group\s+by|partition\s+by|distinct|join|union|intersect|except|in\s*\(\s*select)\b"
    r"|=\s*\w+\s*\.",
    re.IGNORECASE,
)
_KEEPS_APART = re.compile(r"\bcollate\s+binary\b", re.IGNORECASE)


def find_split_spellings(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if large and small letters split what belongs together.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables with one spelling.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    if not _PUTS_TOGETHER.search(sql) or _KEEPS_APART.search(sql) or IS_RANDOM.search(sql):
        return ""
    spellings = _Spellings(finding.sql)
    for table in finding.used_tables:
        for column in filter(spellings.has, table.columns):
            query = f"SELECT DISTINCT {quote(column.name)} FROM {quote(table.name)}"  # noqa: S608 (quoted)
            spellings.learn(column, (cell for (cell,) in db.execute(query)))
    if not spellings.example:
        return ""
    for table in finding.tables:
        copy_table(db, other, table, spellings.find_change)
    copy_the_rest(db, other, finding)
    limit()
    rows, others = (_show(each.execute(sql)) for each in (db, other))
    if are_same(rows, others, is_ordered=False):
        return ""
    name, first, second = spellings.example
    return _ARE_APART.format(name=show_name(name), one=first, other=second)


class _Spellings:
    """The texts in the columns of a question, each with the spelling that comes first.

    Attributes:
        example: A column with two spellings of a text in the files, or nothing.
    """

    def __init__(self, sql: str) -> None:
        self.example: tuple[str, str, str] | None = None
        self._sql = sql.lower()
        self._first: dict[str, str] = {}

    def has(self, column: Column) -> bool:
        """Return whether a question names a column of texts."""
        is_text = not (column.is_number or column.is_date or column.is_amount or column.is_code)
        return is_text and column.name.lower() in self._sql

    def learn(self, column: Column, cells: Iterator[Value]) -> None:
        """Note the first spelling of each text in a column."""
        for cell in cells:
            if not isinstance(cell, str):
                continue
            first = self._first.setdefault(write_small(cell), cell)
            if first != cell and not self.example:
                self.example = column.name, first, cell

    def find_change(self, column: Column) -> Change | None:
        """Return what to write for the cells of a column, or None if it stays as it is."""
        return ("TEXT", self._write) if self.has(column) else None

    def _write(self, cell: Value) -> Value:
        return self._first.get(write_small(cell), cell) if isinstance(cell, str) else cell


def _show(rows: Iterator[tuple[Value, ...]]) -> Iterator[tuple[str, ...]]:
    for row in rows:
        yield tuple(
            f"{cell:.12g}" if isinstance(cell, (int, float)) else write_small(str(cell))
            for cell in row
        )
