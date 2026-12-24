"""Read the tables in the text of a file."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import islice
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

_MOST_COLUMNS = 500
_ROWS_TO_COMPARE = 20
_CHARS_TO_COMPARE = 65_536

_SHEET = "# Sheet: "
_SEPARATORS = "\t;|,"  # The first one wins if several fit, because 1,5 can be a number.
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,2})?")
_THOUSANDS = re.compile(r"-?[1-9][0-9]{0,2}(?:\.[0-9]{3})+")
_VERSION = re.compile(
    r"(?i:(?<![a-z])(?:versions?|releases?|ver)(?![a-z]))|(?<=[a-z])(?:Version|Release)(?![a-z])"
)
_YEAR = re.compile(r"(?:19|20)[0-9]{2}")
_DATE = re.compile(r"[0-9][-/:][0-9]|[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2,4}")
_PLAIN_NAME = re.compile(r"[^\W\d]\w*")
_AMOUNT_SIGNS = re.compile(r"[0-9.,'%+()\-\s]")
_CURRENCIES = frozenset({"EUR", "USD", "INR", "GBP", "RS", "CHF", "JPY", "CNY", "KR"})
_NO_VALUE = frozenset({"", "-", "n/a", "na", "nan", "none", "null"})
_MOSTLY = 0.9


@dataclass
class Column:
    """What the cells of one column have in common."""

    name: str
    numbers: int = 0
    values: int = 0
    points: int = 0  # How many numbers have a point, and how many of those could be 1.200.
    groups: int = 0
    amount: str = ""  # The first cell that is an amount, but not a number to calculate with.
    grouped: str = ""
    is_code: bool = False  # Whether 3.1 and 3.10 are different here.

    def add(self, cell: str) -> None:
        """Count a cell, which has no spaces around it."""
        if _is_missing(cell):
            return
        self.values += 1
        if _NUMBER.fullmatch(cell):
            self.numbers += 1
            if "." in cell:
                self.points += 1
                self.groups += _THOUSANDS.fullmatch(cell) is not None
                self.grouped = self.grouped or cell
        elif not self.amount and _is_amount(cell):
            self.amount = cell

    @property
    def is_number(self) -> bool:
        return 0 < self.numbers == self.values and not self.is_code

    @property
    def seems_a_number(self) -> bool:
        """Whether it counts as text, although some of its values are numbers or amounts."""
        return bool(self.numbers or self.amount) and not self.is_number and not self.is_code

    def finish(self, name: str, separator: str) -> None:
        """Name the column, and look again at what seems to be a number.

        A file with semicolons comes from a country that writes 1,5 and 1.200.
        """
        self.name = name
        self.is_code = self.points > 0 and bool(_VERSION.search(name))
        if separator == ";" and 0 < self.points == self.groups:
            self.amount, self.numbers = self.grouped, 0

    def describe(self) -> str:
        name = self.name if _PLAIN_NAME.fullmatch(self.name) else quote(self.name)
        if self.is_number:
            return f"{name} (number)"
        if self.numbers and not self.is_code:
            return f"{name} (text, because only {self.numbers} of {self.values} are numbers)"
        if self.amount:
            return (
                f"{name} (text such as {self.amount[:30]!r}, so use REPLACE and CAST before "
                "you calculate)"
            )
        return name


class Row(NamedTuple):
    """A row as it is in the file."""

    text: str  # Without its line end.
    cells: list[str]


@dataclass
class Table:
    """A table in the text. Its rows are read again each time, and not kept."""

    name: str
    read_rows: Callable[[], Iterator[Row]]
    title: str = ""
    separator: str = ""  # What is between two cells in the file, or empty for a workbook.
    heading: Row | None = None  # The first row, if it holds the names of the columns.
    columns: list[Column] = field(default_factory=list)
    count: int = 0

    def rows(self) -> Iterator[Row]:
        """Yield the rows below the names. Each has as many cells as the table is wide."""
        rows = self.filled_rows()
        if self.heading:
            next(rows, None)
        for text, cells in rows:
            yield Row(text, cells + [""] * (len(self.columns) - len(cells)))

    def filled_rows(self) -> Iterator[Row]:
        """Yield the rows that aren't empty."""
        return (row for row in self.read_rows() if any(cell.strip() for cell in row.cells))

    def describe(self) -> str:
        title = f" (sheet {self.title!r})" if self.title else ""
        columns = ", ".join(column.describe() for column in self.columns)
        rows = "row" if self.count == 1 else "rows"
        return f"{show_name(self.name)}{title} has {self.count} {rows}: {columns}"


def find_tables(text: str, kind: str, name: str) -> list[Table]:
    """Return the tables in a text that have rows.

    Args:
        text: The text of a file.
        kind: ``"csv"``, ``"tsv"``, ``"sheets"`` for the text of a workbook, or ``""`` for other
            text.
        name: The name for the first table. The next one is called ``name_2``, and so on.
    """
    return [table for table in _find_tables(text, kind, name) if _measure(table)]


def _find_tables(text: str, kind: str, name: str) -> Iterator[Table]:
    if kind in ("csv", "tsv"):
        head = text[:_CHARS_TO_COMPARE].lstrip("\r\n")
        separator = "\t" if kind == "tsv" and "\t" in head else _find_separator(head)
        yield Table(name, lambda: _read_records(text, separator), separator=separator)
    if kind == "sheets":
        for number, sheet in enumerate(text.removeprefix(_SHEET).split(f"\n{_SHEET}"), 1):
            title, _, cells = sheet.partition("\n")
            rows = [Row(line, line.split("\t")) for line in cells.split("\n")]
            sheet_name = name if number == 1 else f"{name}_{number}"
            yield Table(sheet_name, lambda rows=rows: iter(rows), title)  # type: ignore[misc]


def _find_separator(head: str) -> str:
    """Return the separator that divides the first rows of a text into equally many cells.

    If several do so in every row, the first one of ``_SEPARATORS`` is right, because a comma can
    be in every number. Otherwise, it's the one that fits most rows.
    """
    best, best_fit = ",", (0, 0)
    for separator in _SEPARATORS:
        reader = csv.reader(io.StringIO(head, newline=""), delimiter=separator)
        widths = []
        with suppress(csv.Error):
            widths = [len(cells) for cells in islice(reader, _ROWS_TO_COMPARE)]
        if not widths or widths[0] == 1:
            continue
        fit = (widths.count(widths[0]), widths[0])
        if fit[0] == len(widths):
            return separator
        if fit > best_fit:
            best, best_fit = separator, fit
    return best


def _read_records(text: str, separator: str) -> Iterator[Row]:
    """Yield each row with its own text, which has several lines if a cell has a line break."""
    taken: list[str] = []

    def _take() -> Iterator[str]:
        for line in io.StringIO(text, newline=""):
            taken.append(line)
            yield line

    for cells in csv.reader(_take(), delimiter=separator):
        yield Row("".join(taken).rstrip("\r\n"), cells)
        taken.clear()


def read_lines(text: str, table: Table | None) -> Iterator[str]:
    if table and table.separator:
        return (row.text for row in table.read_rows())
    return (line.rstrip("\n") for line in io.StringIO(text, newline=None))


def _measure(table: Table) -> bool:
    """Read the names and kinds of the columns, or return False if it isn't a table."""
    rows = table.filled_rows()
    try:
        first = next(rows, None)
        if first is None:
            return False
        head = [cell.strip() for cell in first.cells]
        table.columns = [Column("") for _ in head]
        for row in rows:
            _count_row(table, row.cells)
            if len(table.columns) > _MOST_COLUMNS:
                return False
    except csv.Error:
        return False
    if _holds_names(head, table.columns):
        table.heading = first
    else:
        _count_row(table, head)
    names = _name_columns(head if table.heading else [], len(table.columns))
    for column, name in zip(table.columns, names, strict=True):
        column.finish(name, table.separator)
    return len(table.columns) <= _MOST_COLUMNS


def _count_row(table: Table, cells: Sequence[str]) -> None:
    table.count += 1
    table.columns += [Column("") for _ in range(len(cells) - len(table.columns))]
    for column, cell in zip(table.columns, cells, strict=False):
        column.add(cell.strip())


def _holds_names(cells: Sequence[str], columns: Sequence[Column]) -> bool:
    """Return whether the first row names the columns, by what is below it.

    A number or an amount tells that the row has no names, except a year. So does a date, unless
    a cell above numbers is something else, such as ``2026-10``.
    """
    if any(
        (_NUMBER.fullmatch(cell) or _is_amount(cell)) and not _YEAR.fullmatch(cell)
        for cell in cells
    ):
        return False
    return not any(_DATE.search(cell) for cell in cells) or any(
        column.is_number and not _is_missing(cell) and not _YEAR.fullmatch(cell)
        for cell, column in zip(cells, columns, strict=False)
    )


def _name_columns(cells: Sequence[str], width: int) -> list[str]:
    """Return a name for each column, all different. SQLite ignores upper and lower case."""
    names: list[str] = []
    taken: set[str] = set()
    for number in range(1, width + 1):
        given = " ".join(cells[number - 1].split()) if number <= len(cells) else ""
        name = base = given or f"column_{number}"
        suffix = 2
        while name.lower() in taken:
            name = f"{base}_{suffix}"
            suffix += 1
        taken.add(name.lower())
        names.append(name)
    return names


def _is_missing(cell: str) -> bool:
    """Return whether a cell says that there is no value."""
    return cell.lower() in _NO_VALUE


def _is_amount(cell: str) -> bool:
    """Return whether the cell is an amount in a form for people, such as ``1.200,50 €``."""
    if not any(sign.isdigit() for sign in cell) or _DATE.search(cell):
        return False
    rest = _AMOUNT_SIGNS.sub("", cell)
    return all(unicodedata.category(sign) == "Sc" for sign in rest) or rest.upper() in _CURRENCIES


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def show_name(name: str) -> str:
    """Return the name of a table as a question has to write it."""
    return name if _PLAIN_NAME.fullmatch(name) else quote(name)


def read_cells(table: Table) -> Iterator[list[str | None]]:
    """Yield the cells of each row without spaces around them, and None for a missing value."""
    for _, cells in table.rows():
        yield [
            None if not cell or (column.is_number and _is_missing(cell)) else cell
            for cell, column in zip(map(str.strip, cells), table.columns, strict=True)
        ]


def write_value(value: object) -> str:
    """Return a value as text, without the noise at the end of a calculated number."""
    if value is None:
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else f"{value:.15g}"
    return str(value)
