"""Answer a question in SQL about the lines and the tables of a text, without changing it."""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import sys
import unicodedata
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from itertools import islice
from time import monotonic
from typing import TYPE_CHECKING, NamedTuple

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from collections.abc import Set as AbstractSet

MOST_SECONDS = 20.0
_MOST_ROWS = 200
_MOST_CHARS = 7_000  # With the label, that is below what the execution loop passes on.
_MOST_CELL_CHARS = 500
_MOST_COLUMNS = 500
_LEAST_VALUE_BYTES = 1_000_000
_STEPS_BETWEEN_CHECKS = 100
_ROWS_TO_COMPARE = 20
_CHARS_TO_COMPARE = 65_536

_SHEET = "# Sheet: "
_SEPARATORS = "\t;|,"  # The first one wins if several fit, because 1,5 can be a number.
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,2})?")
_THOUSANDS = re.compile(r"-?[1-9][0-9]{0,2}(?:\.[0-9]{3})+")
_VERSION = re.compile(r"\b(?:version|release)\b", re.IGNORECASE)
_YEAR = re.compile(r"(?:19|20)[0-9]{2}")
_DATE = re.compile(r"[0-9][-/:][0-9]|[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2,4}")
_PLAIN_NAME = re.compile(r"[^\W\d]\w*")
_AMOUNT_SIGNS = re.compile(r"[0-9.,'%+()\-\s]")
_CURRENCIES = frozenset({"EUR", "USD", "INR", "GBP", "RS", "CHF", "JPY", "CNY", "KR"})
_NO_VALUE = frozenset({"", "-", "n/a", "na", "nan", "none", "null"})
_TEXT_IN_SQL = re.compile(r"'(?:[^']|'')*'")
_GROUPS_BY_LINE = re.compile(r"\bgroup\s+by\s+(?:\w+\()?text\b", re.IGNORECASE)
_MOSTLY = 0.9
_DECIMALS = re.compile(r"[0-9]\.[0-9]|\b(?:real|float|avg|total)\b|[0-9]e[0-9]", re.IGNORECASE)
_ALLOWED_ACTIONS = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE})


class QueryError(HachiError):
    """A question can't be answered. The message tells the model why.

    Attributes:
        tables: The tables and columns that a question can use, in words from the file.
    """

    def __init__(self, detail: str, tables: str) -> None:
        super().__init__(detail, code="tools.query", http_status=422)
        self.tables = tables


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

    def finish(self, name: str, separator: str) -> None:
        """Name the column, and look again at what seems to be a number.

        A file with semicolons comes from a country that writes 1,5 and 1.200.
        """
        self.name = name
        self.is_code = bool(_VERSION.search(name))
        if separator == ";" and 0 < self.points == self.groups:
            self.amount, self.numbers = self.grouped, 0

    def describe(self) -> str:
        name = self.name if _PLAIN_NAME.fullmatch(self.name) else _quote(self.name)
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
        return f"{self.name}{title} has {self.count} {rows}: {columns}"


@dataclass(frozen=True, slots=True)
class Finding:
    """What a question finds.

    Attributes:
        cursor: The rows, which are read while the question is open.
        sql: The question.
        tables: The tables in the file.
        described: The tables and columns that a question can use, in words from the file.
        used: The names of the tables that the question reads, in lower case.
    """

    cursor: sqlite3.Cursor
    sql: str
    tables: Sequence[Table]
    described: str
    used: AbstractSet[str]

    @property
    def columns(self) -> list[str]:
        """The names of the columns that the question asks for."""
        if self.cursor.description is None:
            raise sqlite3.DatabaseError("not authorized")
        return [str(column[0]) for column in self.cursor.description]

    def read_values(self, table: Table) -> Iterator[tuple[object, ...]]:
        """Yield the rows of *table* as the question sees them, in the order of the file."""
        return self.cursor.connection.execute(f"SELECT * FROM {table.name}")  # noqa: S608 (constant)

    def count_lines(self) -> tuple[int, int]:
        """Return how many lines the file has, and how many different ones."""
        sql = "SELECT COUNT(*), COUNT(DISTINCT text) FROM lines"
        lines, different = self.cursor.connection.execute(sql).fetchone()
        return lines, different

    def warn(self) -> str:
        """Return a sentence about a question that easily misleads, or an empty text."""
        code = _TEXT_IN_SQL.sub("", self.sql)
        if "/" in code and not _DECIMALS.search(code):
            return (
                " A division of two whole numbers drops the rest, so 1 / 2 is 0. "
                "Multiply by 1.0 first to keep the decimals."
            )
        if _GROUPS_BY_LINE.search(code):
            lines, different = self.count_lines()
            if different > lines * _MOSTLY:
                return (
                    " Almost every line is different, for example because of a time or a number. "
                    "To count kinds of lines, group by the part that says the kind, such as "
                    "split_part(text, ' ', 3)."
                )
        return ""


def ask(text: str, sql: str, kind: str, names: Iterable[str] = ()) -> str:
    """Return the answer to *sql* as text, below a description of the tables.

    The arguments and the errors are those of ``open_question``.
    """
    with open_question(text, sql, kind, names) as finding:
        return f"{finding.described}\n\n{_show(finding)}{finding.warn()}"


@contextmanager
def open_question(text: str, sql: str, kind: str, names: Iterable[str] = ()) -> Iterator[Finding]:
    """Ask *sql* about a text, and give its rows inside the block.

    The table ``lines`` holds each line with its number. A text that is a table is also the
    table ``data``, and further sheets of a workbook are ``data_2`` and so on. A row of a CSV
    file is one line there, also if a cell has a line break.

    Args:
        text: The text of a file.
        sql: One ``SELECT`` statement for SQLite.
        kind: ``"csv"``, ``"sheets"`` for the text of a workbook, or ``""`` for other text.
        names: More names for the first table, because a model may call it like the file.

    Raises:
        QueryError: If the statement has a mistake, takes too long, or would do more than read.
    """
    text = text.removeprefix("\ufeff")
    tables = [table for table in _find_tables(text, kind) if _measure(table)]
    described = "\n".join([*(table.describe() for table in tables), "lines (number, text)"])
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        for table in tables:
            _fill(db, table)
        db.execute("CREATE TABLE lines (number INTEGER PRIMARY KEY, text TEXT)")
        if not tables or "lines" in sql.lower():
            lines = _read_lines(text, tables[0] if tables else None)
            db.executemany("INSERT INTO lines VALUES (?, ?)", enumerate(lines, 1))
        _add_names(db, tables[0].name if tables else "lines", ("data", *names))
        used = _limit(db, len(text))
        try:
            cursor = db.execute(sql)
            yield Finding(cursor, sql, tables, described, frozenset(used))
        # Before Python 3.12, a second statement is a warning.
        except (sqlite3.Error, sqlite3.Warning, OverflowError, ValueError) as exc:
            raise QueryError(_explain(exc), described) from exc


def _find_tables(text: str, kind: str) -> Iterator[Table]:
    if kind == "csv":
        separator = _find_separator(text)
        yield Table("data", lambda: _read_records(text, separator), separator=separator)
    if kind == "sheets":
        for number, sheet in enumerate(text.removeprefix(_SHEET).split(f"\n{_SHEET}"), 1):
            title, _, cells = sheet.partition("\n")
            rows = [Row(line, line.split("\t")) for line in cells.split("\n")]
            name = "data" if number == 1 else f"data_{number}"
            yield Table(name, lambda rows=rows: iter(rows), title)  # type: ignore[misc]


def _find_separator(text: str) -> str:
    """Return the separator that divides the first rows into equally many cells."""
    head = text[:_CHARS_TO_COMPARE].lstrip("\r\n")

    def _count_fits(separator: str) -> tuple[int, int]:
        reader = csv.reader(io.StringIO(head, newline=""), delimiter=separator)
        with suppress(csv.Error):
            widths = [len(cells) for cells in islice(reader, _ROWS_TO_COMPARE)]
            if widths and widths[0] > 1:
                return widths.count(widths[0]), widths[0]
        return 0, 0

    best = max(_SEPARATORS, key=_count_fits)
    return best if _count_fits(best)[0] else ","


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


def _read_lines(text: str, table: Table | None) -> Iterator[str]:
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

    A cell that isn't a number above numbers is a name, such as ``2026-10``. Otherwise, a date
    or a number tells that the row has no names, except a year.
    """
    if any(
        column.is_number and not _is_missing(cell) and not _NUMBER.fullmatch(cell)
        for cell, column in zip(cells, columns, strict=False)
    ):
        return True
    return not any(
        (_NUMBER.fullmatch(cell) and not _YEAR.fullmatch(cell)) or _DATE.search(cell)
        for cell in cells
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


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _fill(db: sqlite3.Connection, table: Table) -> None:
    kinds = ", ".join(
        f"{_quote(column.name)} {'NUMERIC' if column.is_number else 'TEXT'}"
        for column in table.columns
    )
    db.execute(f"CREATE TABLE {table.name} ({kinds})")
    places = ", ".join("?" * len(table.columns))
    sql = f"INSERT INTO {table.name} VALUES ({places})"  # noqa: S608 (constants)
    db.executemany(sql, _values(table))


def _add_names(db: sqlite3.Connection, table: str, names: Iterable[str]) -> None:
    """Let a question call *table* by other names too, except by one that has a meaning."""
    for name in names:
        with suppress(sqlite3.Error, ValueError):
            db.execute(f"CREATE VIEW {_quote(name)} AS SELECT * FROM {table}")  # noqa: S608 (constant)


def _values(table: Table) -> Iterator[list[str | None]]:
    for _, cells in table.rows():
        yield [
            None if not cell or (column.is_number and _is_missing(cell)) else cell
            for cell, column in zip(map(str.strip, cells), table.columns, strict=True)
        ]


def _limit(db: sqlite3.Connection, size: int) -> set[str]:
    """Allow nothing but reading the tables, for a limited time.

    Args:
        db: The database with the tables.
        size: How many characters the file has. A value can't be much larger than that.

    Returns:
        A set that gets the name of each table that a question reads.
    """
    used: set[str] = set()
    db.create_function("split_part", 3, _split_part, deterministic=True)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, max(_LEAST_VALUE_BYTES, 4 * size))
    db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    if sys.version_info >= (3, 12):
        # Otherwise a mistyped name in double quotes is a text, and its sum is 0.
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
    end = monotonic() + MOST_SECONDS
    db.set_progress_handler(lambda: monotonic() > end, _STEPS_BETWEEN_CHECKS)

    def _authorize(action: int, table: str | None, name: str | None, *_where: object) -> int:
        if action == sqlite3.SQLITE_READ and table:
            used.add(table.lower())
        is_function = action == sqlite3.SQLITE_FUNCTION and name != "load_extension"
        is_allowed = is_function or action in _ALLOWED_ACTIONS
        return sqlite3.SQLITE_OK if is_allowed else sqlite3.SQLITE_DENY

    db.set_authorizer(_authorize)
    return used


def _split_part(text: object, separator: object, number: object) -> str | None:
    """Return the part with a *number* from 1 on, or from the end if negative."""
    if text is None or not separator:
        return None
    parts = str(text).split(str(separator))
    place = int(str(number))
    index = place - 1 if place > 0 else len(parts) + place
    return parts[index] if place and 0 <= index < len(parts) else ""


def _show(finding: Finding) -> str:
    lines = [" | ".join(finding.columns)]
    size = 0
    for row in finding.cursor:
        line = " | ".join(_show_cell(cell) for cell in row)
        size += len(line) + 1
        if len(lines) > _MOST_ROWS or size > _MOST_CHARS:
            lines.append(
                f"Only the first {len(lines) - 1} rows are shown. Ask for totals, use LIMIT "
                "and OFFSET for the rest, or save all of them with save_as."
            )
            return "\n".join(lines)
        lines.append(line)
    count = len(lines) - 1
    lines.append(f"({count} {'row' if count == 1 else 'rows'})" if count else "No rows.")
    return "\n".join(lines)


def write_value(value: object) -> str:
    """Return a value as text, without the noise at the end of a calculated number."""
    if value is None:
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else f"{value:.15g}"
    return str(value)


def _show_cell(value: object) -> str:
    text = " ".join(write_value(value).split())
    return text if len(text) <= _MOST_CELL_CHARS else f"{text[:_MOST_CELL_CHARS]}..."


def _explain(exc: Exception) -> str:
    detail = str(exc)
    if "interrupted" in detail:
        return f"The question took longer than {MOST_SECONDS:g} seconds. Ask for less at once."
    if "not authorized" in detail or "prohibited" in detail:
        return "Only a SELECT that reads the tables works here. This tool changes nothing."
    return detail
