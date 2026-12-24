"""Answer a question in SQL about the lines and the tables of a text, without changing it."""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from itertools import chain
from time import monotonic
from typing import TYPE_CHECKING

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

MOST_SECONDS = 20.0
_MOST_ROWS = 200
_MOST_CHARS = 7_000  # With the label, that is below what the execution loop passes on.
_MOST_CELL_CHARS = 500
_MOST_COLUMNS = 500
_MOST_VALUE_BYTES = 50_000_000
_STEPS_BETWEEN_CHECKS = 20_000

_SHEET = "# Sheet: "
_DELIMITERS = ",;\t|"
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,2})?")
_YEAR = re.compile(r"(?:19|20)[0-9]{2}")
_DATE = re.compile(r"[0-9][-/:][0-9]|[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2,4}")
_PLAIN_NAME = re.compile(r"[^\W\d]\w*")
_AMOUNT_SIGNS = re.compile(r"[0-9.,'%+()\-\s]")
_CURRENCIES = frozenset({"EUR", "USD", "INR", "GBP", "RS", "CHF", "JPY", "CNY", "KR"})
_NO_VALUE = frozenset({"", "-", "n/a", "na", "nan", "none", "null"})
_ALLOWED_ACTIONS = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE})


def is_missing(cell: str) -> bool:
    """Return whether a cell says that there is no value."""
    return cell.lower() in _NO_VALUE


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
    amount: str = ""  # The first cell that is an amount, but not a number to calculate with.

    def add(self, cell: str) -> None:
        if is_missing(cell):
            return
        self.values += 1
        if _NUMBER.fullmatch(cell):
            self.numbers += 1
        elif not self.amount and _is_amount(cell):
            self.amount = cell

    @property
    def is_number(self) -> bool:
        return 0 < self.numbers == self.values

    def describe(self) -> str:
        name = self.name if _PLAIN_NAME.fullmatch(self.name) else _quote(self.name)
        if self.is_number:
            return f"{name} (number)"
        if self.numbers:
            return f"{name} (text, because only {self.numbers} of {self.values} are numbers)"
        if self.amount:
            return (
                f"{name} (text such as {self.amount[:30]!r}, so use REPLACE and CAST before "
                "you calculate)"
            )
        return name


@dataclass
class Table:
    """A table in the text. Its rows are read again each time, and not kept."""

    name: str
    read_rows: Callable[[], Iterator[list[str]]]
    title: str = ""
    separator: str = ","
    has_names: bool = False  # Whether the first row holds the names of the columns.
    columns: list[Column] = field(default_factory=list)
    count: int = 0

    def cells(self) -> Iterator[list[str]]:
        """Yield the rows below the names, each as long as the table is wide."""
        rows = _filled(self)
        if self.has_names:
            next(rows, None)
        for row in rows:
            yield row + [""] * (len(self.columns) - len(row))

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
        tables: The tables in the file.
        described: The tables and columns that a question can use, in words from the file.
    """

    cursor: sqlite3.Cursor
    tables: Sequence[Table]
    described: str

    @property
    def columns(self) -> list[str]:
        """The names of the columns that the question asks for."""
        if self.cursor.description is None:
            raise sqlite3.DatabaseError("not authorized")
        return [str(column[0]) for column in self.cursor.description]


def ask(text: str, sql: str, kind: str, names: Iterable[str] = ()) -> str:
    """Return the answer to *sql* as text, below a description of the tables.

    The arguments and the errors are those of ``open_question``.
    """
    with open_question(text, sql, kind, names) as finding:
        return f"{finding.described}\n\n{_show(finding)}"


@contextmanager
def open_question(text: str, sql: str, kind: str, names: Iterable[str] = ()) -> Iterator[Finding]:
    """Ask *sql* about a text, and give its rows inside the block.

    The table ``lines`` holds each line with its number. A text that is a table is also the
    table ``data``, and further sheets of a workbook are ``data_2`` and so on.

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
            lines = (line.rstrip("\n") for line in io.StringIO(text, newline=None))
            db.executemany("INSERT INTO lines VALUES (?, ?)", enumerate(lines, 1))
        _add_names(db, "data" if tables else "lines", ("data", *names))
        _limit(db)
        try:
            yield Finding(db.execute(sql), tables, described)
        # Before Python 3.12, a second statement is a warning.
        except (sqlite3.Error, sqlite3.Warning, OverflowError, ValueError) as exc:
            raise QueryError(_explain(exc), described) from exc


def _find_tables(text: str, kind: str) -> Iterator[Table]:
    if kind == "csv":
        head = text.lstrip("\r\n").partition("\n")[0]
        delimiter = max(_DELIMITERS, key=head.count)
        yield Table(
            "data",
            lambda: csv.reader(io.StringIO(text, newline=""), delimiter=delimiter),
            separator=delimiter,
        )
    if kind == "sheets":
        for number, sheet in enumerate(text.removeprefix(_SHEET).split(f"\n{_SHEET}"), 1):
            title, _, cells = sheet.partition("\n")
            rows = [line.split("\t") for line in cells.split("\n")]
            name = "data" if number == 1 else f"data_{number}"
            yield Table(name, lambda rows=rows: iter(rows), title)  # type: ignore[misc]


def _filled(table: Table) -> Iterator[list[str]]:
    """Yield the cells of each row that isn't empty."""
    for row in table.read_rows():
        cells = [cell.strip() for cell in row]
        if any(cells):
            yield cells


def _measure(table: Table) -> bool:
    """Read the names and kinds of the columns, or return False if it isn't a table."""
    rows = _filled(table)
    try:
        first = next(rows, [])
        table.has_names = _holds_names(first)
        width = len(first)
        table.columns = [Column("") for _ in first]
        for row in rows if table.has_names else chain([first], rows):
            if len(row) > width:
                table.columns += [Column("") for _ in range(len(row) - width)]
                width = len(row)
            if width > _MOST_COLUMNS:
                return False
            for column, cell in zip(table.columns, row, strict=False):
                column.add(cell)
            table.count += 1
    except csv.Error:
        return False
    names = _name_columns(first if table.has_names else [], width)
    for column, name in zip(table.columns, names, strict=True):
        column.name = name
    return bool(table.columns)


def _holds_names(cells: Sequence[str]) -> bool:
    """Return whether the first row names the columns. Years can be names, other numbers not."""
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
    for row in table.cells():
        yield [
            None if not cell or (column.is_number and is_missing(cell)) else cell
            for cell, column in zip(row, table.columns, strict=True)
        ]


def _limit(db: sqlite3.Connection) -> None:
    """Allow nothing but reading the tables, for a limited time."""
    db.create_function("split_part", 3, _split_part, deterministic=True)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MOST_VALUE_BYTES)
    db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    end = monotonic() + MOST_SECONDS
    db.set_progress_handler(lambda: monotonic() > end, _STEPS_BETWEEN_CHECKS)

    def _authorize(action: int, _table: str | None, name: str | None, *_where: object) -> int:
        is_function = action == sqlite3.SQLITE_FUNCTION and name != "load_extension"
        is_allowed = is_function or action in _ALLOWED_ACTIONS
        return sqlite3.SQLITE_OK if is_allowed else sqlite3.SQLITE_DENY

    db.set_authorizer(_authorize)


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
                f"Only the first {len(lines) - 1} rows are shown. Ask for totals, put all rows "
                "in a file with save_query_result, or use LIMIT and OFFSET for the rest."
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
        value = round(value, 10)
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else str(value)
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
