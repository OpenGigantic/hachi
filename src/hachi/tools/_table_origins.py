"""Find the rows of a file that a question returns, so they can be saved as they were there.

SQLite calculates with ``80.50`` as 80.5, and it doesn't tell where a value comes from. So the
rows of the file are looked up by the values of the columns that the question didn't change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from hashlib import blake2b
from typing import TYPE_CHECKING

from hachi.tools._file_table import write_value

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.tools._file_table import Row, Table
    from hachi.tools._table_questions import Finding

    RowText = str | tuple[str, ...]

_NAME = r'"(?:[^"]|"")+"|\w+'
_TEXT_IN_SQL = re.compile(r"'(?:[^']|'')*'")
# A name after AS, with the column before it if nothing else is there.
_NEW_NAME = re.compile(
    rf"(?:(?:\bselect|\bdistinct|,)\s*(?:(?:{_NAME})\.)?({_NAME})\s+)?\bas\s+({_NAME})",
    re.IGNORECASE,
)
_NEW_NAME_WITHOUT_AS = re.compile(rf"\)\s+({_NAME})")


@dataclass(frozen=True, slots=True)
class _Part:
    """A table that a question reads.

    Attributes:
        table: The table.
        places: For each column of the answer its place in the table, or None if it isn't there
            or the question calculates it.
        is_copy: Whether a row can be taken as it is, with its separators. Otherwise, only the
            cells of the columns in the answer are kept.
    """

    table: Table
    places: Sequence[int | None]
    is_copy: bool

    @property
    def is_whole(self) -> bool:
        """Whether the answer has every column of the table."""
        return set(range(len(self.table.columns))) <= set(self.places)


@dataclass(slots=True)
class Origins:
    """The rows of tables, by their values in the columns that a question doesn't change.

    Attributes:
        parts: The tables that the question reads.
        known: For each column of the answer, whether it is a column of one of the tables.
    """

    parts: Sequence[_Part]
    known: Sequence[bool]
    _rows: dict[bytes, RowText] = field(default_factory=dict)
    _counts: dict[bytes, int] = field(default_factory=dict)  # Only of rows that repeat.
    _mixed: dict[bytes, list[RowText]] = field(default_factory=dict)
    _taken: dict[bytes, int] = field(default_factory=dict)
    _cells: _Cells | None = None  # Only if a row of the answer can come from several tables.

    @property
    def is_unsure(self) -> bool:
        """Whether the rows found have a value that the files write in more than one way.

        Nothing is lost if the answer has all columns, and each of those rows.
        """
        if self._cells is not None and self._cells.is_unsure:
            return True
        if not all(part.is_whole for part in self.parts):
            return bool(self._taken)
        return any(taken < len(self._mixed[key]) for key, taken in self._taken.items())

    def read(self, finding: Finding) -> None:
        """Remember the rows of each table."""
        if len(self.parts) > 1:
            self._cells = _Cells(self.known)
        for part in self.parts:
            has_whole_rows = [place is not None for place in part.places] == self.known
            values_and_rows = zip(finding.read_values(part.table), part.table.rows(), strict=True)
            for values, row in values_and_rows:
                if has_whole_rows:
                    self._add(part, values, row)
                if self._cells is not None:
                    self._cells.add(part.places, values, row)

    def _add(self, part: _Part, values: Sequence[object], row: Row) -> None:
        key = _make_key([values[place] for place in part.places if place is not None])
        text = (
            row.text
            if part.is_copy
            else tuple("" if place is None else row.cells[place] for place in part.places)
        )
        if key not in self._rows:
            self._rows[key] = text
        elif key in self._mixed:
            self._mixed[key].append(text)
        elif text == self._rows[key]:
            self._counts[key] = self._counts.get(key, 1) + 1
        else:
            self._mixed[key] = [self._rows[key]] * self._counts.get(key, 1) + [text]

    def find(self, answer: Sequence[object]) -> str | list[str]:
        """Return a row of the *answer* as it is in its file, or its cells.

        Rows with the same values are found one after the other, in the order of the files.
        """
        row = self._find_row(answer)
        if isinstance(row, str):
            return row
        if row is None and self._cells is not None:
            return self._cells.find(answer)
        cells = row or map(write_value, answer)
        return [
            cell if is_known else write_value(value)
            for value, cell, is_known in zip(answer, cells, self.known, strict=True)
        ]

    def _find_row(self, answer: Sequence[object]) -> RowText | None:
        pairs = zip(answer, self.known, strict=True)
        key = _make_key([value for value, is_known in pairs if is_known])
        rows = self._mixed.get(key)
        if rows is None:
            return self._rows.get(key)
        taken = self._taken.get(key, 0)
        self._taken[key] = taken + 1
        return rows[min(taken, len(rows) - 1)]

    def name_columns(self, names: Sequence[str]) -> list[str]:
        """Return the names for the answer as they are in the files, or none if they have none."""
        found = [self._name_column(place, name) for place, name in enumerate(names)]
        return [] if None in found else [name for name in found if name is not None]

    def _name_column(self, number: int, name: str) -> str | None:
        part = next((part for part in self.parts if part.places[number] is not None), None)
        place = part.places[number] if part else None
        if part is None or place is None or name != part.table.columns[place].name:
            return name
        heading = part.table.heading
        if heading is None:
            return None
        return heading.cells[place] if place < len(heading.cells) else ""


@dataclass(slots=True)
class _Cells:
    """How the files write each value, for a row that is put together from several tables."""

    known: Sequence[bool]
    is_unsure: bool = False
    _texts: dict[tuple[int, object], str] = field(default_factory=dict)
    _mixed: set[tuple[int, object]] = field(default_factory=set)

    def add(self, places: Sequence[int | None], values: Sequence[object], row: Row) -> None:
        """Remember the cells of a row that are in the answer."""
        for number, place in enumerate(places):
            if place is None or values[place] is None:
                continue
            key = (number, values[place])
            if self._texts.setdefault(key, row.cells[place]) != row.cells[place]:
                self._mixed.add(key)

    def find(self, answer: Sequence[object]) -> list[str]:
        """Return each value of a row as a file writes it."""
        cells = []
        for key in enumerate(answer):
            self.is_unsure = self.is_unsure or key in self._mixed
            cells.append(self._texts.get(key) or write_value(key[1]))
        return cells


def find_origins(finding: Finding, separator: str) -> Origins | None:
    """Return the rows of the tables for the answer, or None if all of it is calculated.

    Args:
        finding: The question.
        separator: What is between two cells in the new file.
    """
    new_names = _read_new_names(finding.sql)
    columns = [name.lower() for name in finding.columns]
    parts = []
    for table in finding.used_tables:
        by_name = {column.name.lower(): place for place, column in enumerate(table.columns)}
        places = [by_name.get(new_names.get(name, name) or "") for name in columns]
        is_copy = places == list(range(len(by_name))) and separator == table.separator
        parts.append(_Part(table, places, is_copy))
    known = [any(part.places[n] is not None for part in parts) for n in range(len(columns))]
    if not any(known):
        return None
    origins = Origins(parts, known)
    origins.read(finding)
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
