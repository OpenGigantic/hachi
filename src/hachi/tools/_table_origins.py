"""Find the rows of a file that a question returns, so they can be saved as they were there.

SQLite calculates with ``80.50`` as 80.5, and it doesn't tell where a value comes from. So the
rows of the file are looked up by the values of the columns that the question didn't change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from hashlib import blake2b
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.tools._file_table import Finding, Row, Table

    RowText = str | tuple[str, ...]

_NAME = r'"(?:[^"]|"")+"|\w+'
_TEXT_IN_SQL = re.compile(r"'(?:[^']|'')*'")
# A name after AS, with the column before it if nothing else is there.
_NEW_NAME = re.compile(
    rf"(?:(?:\bselect|\bdistinct|,)\s*(?:(?:{_NAME})\.)?({_NAME})\s+)?\bas\s+({_NAME})",
    re.IGNORECASE,
)
_NEW_NAME_WITHOUT_AS = re.compile(rf"\)\s+({_NAME})")


@dataclass(slots=True)
class Origins:
    """The rows of a table, by their values in the columns that a question doesn't change.

    Attributes:
        table: The table.
        places: For each column of the answer its place in the table, or None if the question
            calculates it.
        is_copy: Whether a row can be taken as it is, with its separators. Otherwise, only the
            cells of the columns in the answer are kept.
    """

    table: Table
    places: Sequence[int | None]
    is_copy: bool
    _rows: dict[bytes, RowText] = field(default_factory=dict)
    _counts: dict[bytes, int] = field(default_factory=dict)  # Only of rows that repeat.
    _mixed: dict[bytes, list[RowText]] = field(default_factory=dict)
    _taken: dict[bytes, int] = field(default_factory=dict)

    @property
    def is_unsure(self) -> bool:
        """Whether the rows found have a value that the file writes in more than one way.

        Nothing is lost if the answer has all columns, and each of those rows.
        """
        if not set(range(len(self.table.columns))) <= set(self.places):
            return bool(self._taken)
        return any(taken < len(self._mixed[key]) for key, taken in self._taken.items())

    def add(self, values: Sequence[object], row: Row) -> None:
        """Remember a row of the table by its *values*."""
        key = _make_key([values[place] for place in self.places if place is not None])
        text = (
            row.text
            if self.is_copy
            else tuple("" if place is None else row.cells[place] for place in self.places)
        )
        if key not in self._rows:
            self._rows[key] = text
        elif key in self._mixed:
            self._mixed[key].append(text)
        elif text == self._rows[key]:
            self._counts[key] = self._counts.get(key, 1) + 1
        else:
            self._mixed[key] = [self._rows[key]] * self._counts.get(key, 1) + [text]

    def find(self, answer: Sequence[object]) -> RowText | None:
        """Return the row that a row of the *answer* comes from, or None if there is none.

        Rows with the same values are found one after the other, in the order of the file.
        """
        pairs = zip(answer, self.places, strict=True)
        key = _make_key([value for value, place in pairs if place is not None])
        rows = self._mixed.get(key)
        if rows is None:
            return self._rows.get(key)
        taken = self._taken.get(key, 0)
        self._taken[key] = taken + 1
        return rows[min(taken, len(rows) - 1)]

    def name_columns(self, names: Sequence[str]) -> list[str]:
        """Return the names for the answer as they are in the file, or none if it has none."""
        heading = self.table.heading
        found: list[str] = []
        for name, place in zip(names, self.places, strict=True):
            if place is None or name != self.table.columns[place].name:
                found.append(name)
            elif heading:
                found.append(heading.cells[place] if place < len(heading.cells) else "")
        return found if len(found) == len(names) else []


def find_origins(finding: Finding, table: Table, separator: str) -> Origins | None:
    """Return the rows of *table* for the answer, or None if all of it is calculated.

    Args:
        finding: The question.
        table: The only table that it reads.
        separator: What is between two cells in the new file.
    """
    by_name = {column.name.lower(): place for place, column in enumerate(table.columns)}
    new_names = _read_new_names(finding.sql)
    columns = [name.lower() for name in finding.columns]
    places = [by_name.get(new_names.get(name, name) or "") for name in columns]
    if all(place is None for place in places):
        return None
    is_copy = places == list(range(len(by_name))) and separator == table.separator
    origins = Origins(table, places, is_copy)
    for values, row in zip(finding.read_values(table), table.rows(), strict=True):
        origins.add(values, row)
    return origins


def _make_key(values: Sequence[object]) -> bytes:
    """Return a short key for *values*, because a file can have a million rows."""
    return blake2b(repr(values).encode("utf-8", "surrogatepass"), digest_size=16).digest()


def _read_new_names(sql: str) -> dict[str, str | None]:
    """Return the names that *sql* gives, each with the column it stands for.

    It is None for a calculated value, and for a name that is given twice.
    """
    code = _TEXT_IN_SQL.sub("''", sql)
    given: dict[str, str | None] = {}
    for column, name in _NEW_NAME.findall(code):
        key = _read_name(name)
        given[key] = _read_name(column) if column and key not in given else None
    for name in _NEW_NAME_WITHOUT_AS.findall(code):
        given[_read_name(name)] = None
    return given


def _read_name(name: str) -> str:
    return name.strip('"').replace('""', '"').lower()
