"""Find the rows of a file that a question returns, so they can be saved as they were there.

SQLite calculates with ``80.50`` as 80.5, and it doesn't tell where a value comes from. So the
rows of the file are looked up by the values of the columns that the question didn't change.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import blake2b
from typing import TYPE_CHECKING

from hachi.tools._file_table import write_value
from hachi.tools._select_items import NewName, read_new_names

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from hachi.tools._file_table import Row, Table
    from hachi.tools._table_questions import Finding

    RowText = str | tuple[str, ...]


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


class _Rows:
    """The rows of tables, by their values in some columns of the answer."""

    def __init__(self, finding: Finding, parts: Sequence[_Part], numbers: Sequence[int]) -> None:
        """Read the rows of each table that has all those columns.

        Args:
            finding: The question.
            parts: The tables that it reads.
            numbers: The columns of the answer, counted from 0.
        """
        self.numbers = numbers
        self._texts: dict[bytes, RowText] = {}
        self._counts: dict[bytes, int] = {}  # Only of rows that repeat.
        self._mixed: dict[bytes, list[RowText]] = {}
        self._taken: dict[bytes, int] = {}
        self._holds_whole_rows = True
        for part in parts:
            places = [place for n in numbers if (place := part.places[n]) is not None]
            if len(places) < len(numbers):
                continue
            self._holds_whole_rows &= set(range(len(part.table.columns))) <= set(places)
            is_copy = part.is_copy and len(numbers) == len(part.places)
            for values, row in zip(finding.read_values(part.table), part.table.rows(), strict=True):
                text = row.text if is_copy else tuple(row.cells[place] for place in places)
                self._add(_make_key([values[place] for place in places]), text)

    @property
    def is_unsure(self) -> bool:
        """Whether the rows found have a value that the files write in more than one way.

        Nothing is lost if the answer has all columns, and each of those rows.
        """
        if not self._holds_whole_rows:
            return bool(self._taken)
        return any(taken < len(self._mixed[key]) for key, taken in self._taken.items())

    def _add(self, key: bytes, text: RowText) -> None:
        if key not in self._texts:
            self._texts[key] = text
        elif key in self._mixed:
            self._mixed[key].append(text)
        elif text == self._texts[key]:
            self._counts[key] = self._counts.get(key, 1) + 1
        else:
            self._mixed[key] = [self._texts[key]] * self._counts.get(key, 1) + [text]

    def find(self, answer: Sequence[object]) -> RowText | None:
        """Return the row that a row of the *answer* comes from, or None if there is none.

        Rows with the same values are found one after the other, in the order of the files.
        """
        key = _make_key([answer[number] for number in self.numbers])
        rows = self._mixed.get(key)
        if rows is None:
            return self._texts.get(key)
        taken = self._taken.get(key, 0)
        self._taken[key] = taken + 1
        return rows[min(taken, len(rows) - 1)]


class _Cells:
    """How the files write each value of some columns, for a row that isn't in a file."""

    def __init__(self, finding: Finding, parts: Sequence[_Part]) -> None:
        self.is_unsure = False
        self._texts: dict[tuple[int, object], str] = {}
        self._mixed: set[tuple[int, object]] = set()
        for part in parts:
            for values, row in zip(finding.read_values(part.table), part.table.rows(), strict=True):
                self._add(part.places, values, row)

    def _add(self, places: Sequence[int | None], values: Sequence[object], row: Row) -> None:
        for number, place in enumerate(places):
            if place is None or values[place] is None:
                continue
            key = (number, values[place])
            if self._texts.setdefault(key, row.cells[place]) != row.cells[place]:
                self._mixed.add(key)

    def find(self, number: int, value: object) -> str:
        """Return the *value* of the column *number* of the answer as a file writes it."""
        key = (number, value)
        self.is_unsure = self.is_unsure or key in self._mixed
        return self._texts.get(key) or write_value(value)


class Origins:
    """Finds the rows of an answer in the files, by the values that are the same there."""

    def __init__(self, finding: Finding, parts: Sequence[_Part], chosen: Collection[int]) -> None:
        """Read the rows of the files.

        Args:
            finding: The question.
            parts: The tables that it reads, with at least one column of the answer.
            chosen: The columns of the answer with some values that aren't in the file, such as
                those of a ``CASE``.
        """
        self.parts = parts
        self._finding = finding
        columns = range(len(parts[0].places))
        self._known = [n for n in columns if any(part.places[n] is not None for part in parts)]
        self._unchanged = [number for number in self._known if number not in chosen]
        self._lookups = [_Rows(finding, parts, self._known)]
        self._cells: _Cells | None = None

    @property
    def is_unsure(self) -> bool:
        """Whether a value that was found is in the files in more than one way."""
        return any(lookup.is_unsure for lookup in self._lookups) or (
            self._cells is not None and self._cells.is_unsure
        )

    def find(self, answer: Sequence[object]) -> str | list[str]:
        """Return a row of the *answer* as it is in its file, or its cells."""
        row = self._lookups[0].find(answer)
        numbers: Sequence[int] = self._known
        if row is None and 0 < len(self._unchanged) < len(self._known):
            if len(self._lookups) == 1:
                self._lookups.append(_Rows(self._finding, self.parts, self._unchanged))
            row = self._lookups[1].find(answer)
            numbers = self._unchanged
        if isinstance(row, str):
            return row
        found = dict(zip(numbers, row, strict=True)) if row is not None else {}
        return [
            found[number] if number in found else self._write(number, value)
            for number, value in enumerate(answer)
        ]

    def _write(self, number: int, value: object) -> str:
        if number not in self._known:
            return write_value(value)
        if self._cells is None:
            self._cells = _Cells(self._finding, self.parts)
        return self._cells.find(number, value)

    def name_columns(self, names: Sequence[str]) -> list[str]:
        """Return the names for the answer as they are in the files, or none if they have none."""
        found = [self._name_column(number, name) for number, name in enumerate(names)]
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


def find_origins(finding: Finding, separator: str) -> Origins | None:
    """Return the rows of the tables for the answer, or None if all of it is calculated.

    Args:
        finding: The question.
        separator: What is between two cells in the new file.
    """
    new_names = read_new_names(finding.sql)
    names = [name.lower() for name in finding.columns]
    meanings = [new_names.get(name, NewName(column=name)) for name in names]
    sources = [
        name if meaning.keeps_values else meaning.column
        for name, meaning in zip(names, meanings, strict=True)
    ]
    parts = []
    for table in finding.used_tables:
        by_name = {column.name.lower(): place for place, column in enumerate(table.columns)}
        places = [by_name.get(source) for source in sources]
        is_copy = places == list(range(len(by_name))) and separator == table.separator
        if any(place is not None for place in places):
            parts.append(_Part(table, places, is_copy))
    if not parts:
        return None
    chosen = [number for number, meaning in enumerate(meanings) if meaning.keeps_values]
    return Origins(finding, parts, chosen)


def _make_key(values: Sequence[object]) -> bytes:
    """Return a short key for *values*, because a file can have a million rows."""
    return blake2b(repr(values).encode("utf-8", "surrogatepass"), digest_size=16).digest()
