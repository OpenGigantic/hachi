"""Answer a question in SQL about the tables and the lines of files, without changing them."""

from __future__ import annotations

import logging
import re
import sqlite3
import sys
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from time import monotonic
from typing import TYPE_CHECKING

from hachi.core.errors import HachiError
from hachi.tools._amounts import AmountReader
from hachi.tools._answer_checks import CHECKS
from hachi.tools._compound_questions import find_compounds
from hachi.tools._dates import DateReader
from hachi.tools._dotted_numbers import compare_parts
from hachi.tools._file_table import (
    choose_kind,
    find_tables,
    quote,
    read_cells,
    read_lines,
    show_name,
    write_value,
)
from hachi.tools._line_questions import find_table_with
from hachi.tools._misread_amounts import keeps_units_apart
from hachi.tools._pointed_clocks import find_times_in_numbers
from hachi.tools._question_mistakes import ASK_FOR_LESS, LINES, find_mistake
from hachi.tools._select_items import asks_for_all_columns, write_backticks
from hachi.tools._stopped_clock import stop_the_clock
from hachi.tools._text_functions import add_text_functions
from hachi.tools._unit_sums import only_adds_up

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
    from collections.abc import Set as AbstractSet

    from hachi.tools._compound_questions import Compound
    from hachi.tools._file_table import Table

    FindOther = Callable[[str], "Source | None"]
    Limit = Callable[[], object]
    Check = Callable[[sqlite3.Connection, sqlite3.Connection, "Finding", Limit], str]

logger = logging.getLogger(__name__)

MOST_SECONDS = 20.0
_SECONDS_FOR_A_CHECK = 3.0
_MOST_ROWS = 200
_MOST_CHARS = 7_000  # With the label, that is below what the execution loop passes on.
_MOST_CELL_CHARS = 500
_LEAST_VALUE_BYTES = 1_000_000
_MOST_VALUE_BYTES = 1_000_000_000  # What SQLite allows without another limit.
_STEPS_BETWEEN_CHECKS = 100

MIXED_COLUMNS = (
    "The files don't have the same columns in the same order, and UNION and EXCEPT go by the "
    "order. Name the columns in each SELECT, in the same order. If you do want to mix them, give "
    "them the same names with AS."
)

_IN_QUOTES = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\""
_SORTS_UP = re.compile(
    r"\border\s+by\s+to_(?:number|date)\([^()]*\)(?!\s*(?:desc|nulls)\b)", re.IGNORECASE
)
_KEEPS_WORDS = re.compile(
    r"\b(?:coalesce|ifnull)\s*\(\s*to_number\s*\(([^(),]+)\)\s*,\s*\1\s*\)", re.IGNORECASE
)
_QUOTED = re.compile(r"'([^']*)'")
_NOT_CODE = re.compile(rf"{_IN_QUOTES}|--[^\n]*|/\*.*?\*/", re.DOTALL)
_GROUPS_BY_LINE = re.compile(r"\bgroup\s+by\s+(?:\w+\()?text\b", re.IGNORECASE)
_UNION = re.compile(r"\b(?:union|except|intersect)\b", re.IGNORECASE)
_COUNTS = re.compile(r"\bcount\s*\(", re.IGNORECASE)
_COMPARES = re.compile(r"\b(?:where|having|order\s+by)\b.*", re.IGNORECASE | re.DOTALL)
_MISSING_TABLE = "no such table: "
_UNKNOWN_DATE_FUNCTION = re.compile(
    r"no such function: \w*(?:date|time|strp|parse|year|month|day|week)", re.IGNORECASE
)
_MISSING_COLUMN = re.compile(r"no such column: \"?(?:\w+\.)?([^\"]+?)\"?(?: - .*)?$")
_NO_TABLE = (
    "can't be read as a table. It is empty, it has over 500 columns, or a cell is too long, for "
    "example because its quote never ends. SELECT text FROM lines reads the lines of a file."
)
_ALLOWED_ACTIONS = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE})
_MOSTLY = 0.9
_MOST_TEXTS_SHOWN = 5


class QueryError(HachiError):
    """A question can't be answered. The message tells the model why.

    Attributes:
        tables: The tables and columns that a question can use, in words from the file.
    """

    def __init__(self, detail: str, tables: str) -> None:
        super().__init__(detail, code="tools.query", http_status=422)
        self.tables = tables


@dataclass(frozen=True, slots=True)
class Source:
    """A file that a question reads.

    Attributes:
        text: Its text.
        kind: ``"csv"``, ``"tsv"``, ``"sheets"`` for the text of a workbook, or ``""`` for other
            text.
        names: What a question may call it. The first name is that of its table.
    """

    text: str
    kind: str
    names: Sequence[str] = ()


def _find_no_file(_name: str) -> Source | None:
    return None


@dataclass(frozen=True, slots=True)
class Finding:
    """What a question finds.

    Attributes:
        cursor: The rows, which are read while the question is open.
        sql: The question.
        tables: The tables in the files.
        line_tables: The names of the tables that hold the lines of a text.
        described: The tables and columns that a question can use, in words from the files.
        used: The names of the tables that the question reads, in lower case.
        compounds: The places where it puts the rows of several SELECTs together.
        amounts: What read the amounts in the files.
        dates: What read the dates in them.
    """

    cursor: sqlite3.Cursor
    sql: str
    tables: Sequence[Table]
    line_tables: Sequence[str]
    described: str
    used: AbstractSet[str]
    compounds: Sequence[Compound]
    amounts: AmountReader
    dates: DateReader

    @property
    def columns(self) -> list[str]:
        """The names of the columns that the question asks for."""
        if self.cursor.description is None:
            raise sqlite3.DatabaseError("not authorized")
        return [str(column[0]) for column in self.cursor.description]

    @property
    def used_tables(self) -> list[Table]:
        """The tables that the question reads, without those that hold lines."""
        return [table for table in self.tables if table.name.lower() in self.used]

    @property
    def used_line_tables(self) -> list[str]:
        """The names of the tables with lines that the question reads."""
        return [name for name in self.line_tables if name.lower() in self.used]

    @property
    def mixes_columns(self) -> bool:
        """Whether the question puts different columns below each other."""
        known = {column.name.lower() for table in self.tables for column in table.columns}
        return any(compound.mixes_columns(known) for compound in self.compounds)

    def read_values(self, table: Table) -> Iterator[tuple[object, ...]]:
        """Yield the rows of *table* as the question sees them, in the order of the file."""
        sql = f"SELECT * FROM {quote(table.name)}"  # noqa: S608 (quoted)
        return self.cursor.connection.execute(sql)

    def count_lines(self, name: str) -> tuple[int, int]:
        """Return how many lines the table *name* has, and how many different ones."""
        sql = f"SELECT COUNT(*), COUNT(DISTINCT text) FROM {quote(name)}"  # noqa: S608 (quoted)
        lines, different = self.cursor.connection.execute(sql).fetchone()
        return lines, different

    def warn(self) -> str:
        """Return a sentence about a question that easily misleads, or an empty text.

        Only after its rows were read, it is known which texts have no number.
        """
        if remark := self._warn_about_words():
            return remark
        code = _NOT_CODE.sub("''", self.sql)
        if self.mixes_columns:
            return f" {MIXED_COLUMNS}"
        if (
            _GROUPS_BY_LINE.search(code)
            and _COUNTS.search(code)
            and len(self.used_line_tables) == 1
        ):
            lines, different = self.count_lines(self.used_line_tables[0])
            if different > lines * _MOSTLY:
                return (
                    " Almost every line is different, for example because of a time or a number. "
                    "To count kinds of lines, group by the part that says the kind, such as "
                    "split_part(text, ' ', 3)."
                )
        return ""

    def _warn_about_words(self) -> str:
        """Return a sentence about the texts that ``to_number`` or ``to_date`` couldn't read."""
        is_first = _SORTS_UP.search(self.sql)
        hint = " ORDER BY puts them first. Write NULLS LAST behind it." if is_first else ""
        if self.amounts.unread and not _KEEPS_WORDS.search(self.sql):
            shown = _show_some(self.amounts.unread)
            return f" to_number found no number in {shown}, so they weren't counted.{hint}"
        if self.amounts.zeros:
            return f" {_show_some(self.amounts.zeros)} counted as 0, because it isn't a number."
        if self.dates.unread:
            return f" to_date found no date in {_show_some(self.dates.unread)}.{hint}"
        return self.dates.describe_offsets() if "to_date" in self.sql.lower() else ""

    def describe_texts(self) -> str:
        """Return a sentence about each text that a question compares or sorts like numbers."""
        found = _COMPARES.search(self.sql)
        texts = [
            column.describe()
            for table in self.used_tables
            for column in table.columns
            if found and column.seems_a_number and not column.is_amount
            if _is_word_in(column.name, found[0])
        ]
        return f" Compared letter by letter: {', '.join(texts)}." if texts else ""


def _show_some(texts: Collection[str]) -> str:
    others = " and others" if len(texts) > _MOST_TEXTS_SHOWN else ""
    return f"{', '.join(map(repr, sorted(texts)[:_MOST_TEXTS_SHOWN]))}{others}"


def _is_word_in(word: str, sql: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", sql, re.IGNORECASE))


def ask(source: Source, sql: str, find_other: FindOther = _find_no_file) -> str:
    """Return the answer to *sql* as text, below a description of the tables.

    The arguments and the errors are those of ``open_question``.
    """
    with open_question(source, sql, find_other) as finding:
        return f"{finding.described}\n\n{_show(finding)}{finding.warn()}"


@contextmanager
def open_question(
    source: Source, sql: str, find_other: FindOther = _find_no_file
) -> Iterator[Finding]:
    """Ask *sql* about a file, and give the rows that it finds inside the block.

    The table ``lines`` holds each line of the file with its number. A file that is a table is
    also the table ``data``, and further sheets of a workbook are ``data_2`` and so on. A row of
    a CSV file is one line there, also if a cell has a line break. Any other name of a table is
    that of another file.

    Args:
        source: The file.
        sql: One ``SELECT`` statement for SQLite.
        find_other: Returns the file that a question means by a name, or None.

    Raises:
        QueryError: If the statement has a mistake, takes too long, or would do more than read.
    """
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        desk = _Desk(db, sql)
        desk.add_first(source, needs_lines=LINES in sql.lower())
        try:
            cursor, sql, used = desk.execute(sql, find_other)
            described = desk.describe()
            compounds = find_compounds(db, sql) if _UNION.search(_NOT_CODE.sub("", sql)) else []
            finding = Finding(
                cursor,
                sql,
                desk.tables,
                desk.line_tables,
                described,
                used,
                compounds,
                desk.amounts,
                desk.dates,
            )
            if mistake := find_mistake(db, finding) or desk.compare_answers(finding):
                raise QueryError(mistake, described)
            yield finding
        # Before Python 3.12, a second statement is a warning.
        except (sqlite3.Error, sqlite3.Warning, OverflowError, ValueError) as exc:
            mistake = desk.amounts.mistake or desk.dates.mistake
            detail = mistake or _explain(exc) + desk.find_table(exc, sql)
            raise QueryError(detail, desk.describe() + desk.find_value(exc)) from exc


@dataclass(slots=True)
class _Desk:
    """The database for one question, with the files that it reads."""

    db: sqlite3.Connection
    sql: str = ""
    tables: list[Table] = field(default_factory=list)
    line_tables: list[str] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    unreadable: set[str] = field(default_factory=set)  # Names of files that should be tables.
    size: int = 0
    is_ascii: bool = True  # Whether the files only have the letters from A to Z.
    amounts: AmountReader = field(default_factory=AmountReader)
    dates: DateReader = field(default_factory=DateReader)

    def __post_init__(self) -> None:
        self.dates.add_to(self.db)
        self.db.create_collation("amount", self.amounts.compare)
        self.db.create_collation("parts", compare_parts)
        for count in (1, 2, 3):
            self.db.create_function("to_number", count, self.amounts.to_number)
        self.db.create_function("unit_of", 1, self.amounts.unit_of)

    def add_first(self, source: Source, *, needs_lines: bool) -> None:
        """Add the file that the question is about, as ``data`` and as ``lines``."""
        text = source.text.removeprefix("\ufeff")
        tables = self._add_tables(text, source.kind, "data")
        self.db.execute(f"CREATE TABLE {LINES} (number INTEGER PRIMARY KEY, text TEXT)")
        if not tables or needs_lines:
            self._add_lines(LINES, read_lines(text, tables[0] if tables else None))
        self.line_tables.append(LINES)
        names = ("data", *source.names)
        if source.kind and not tables:
            self.unreadable.update(name.lower() for name in names)
        else:
            self._add_names(tables[0].name if tables else LINES, names)

    def add_other(self, source: Source) -> None:
        """Add another file as a table with its first name."""
        text = source.text.removeprefix("\ufeff")
        name = source.names[0]
        if not self._add_tables(text, source.kind, name):
            if source.kind:
                raise QueryError(f"{quote(name)} {_NO_TABLE}", self.describe())
            columns = "(number INTEGER PRIMARY KEY, text TEXT)"
            self.db.execute(f"CREATE TABLE {quote(name)} {columns}")
            self._add_lines(name, read_lines(text, None))
            self.line_tables.append(name)
        self._add_names(name, source.names)

    def find_table(self, mistake: Exception, sql: str) -> str:
        """Return which table has the column that a question looks for in the lines."""
        found = _MISSING_COLUMN.match(str(mistake))
        reads_lines = _is_word_in(LINES, sql) and not _is_word_in("data", sql)
        return find_table_with(found[1], self.tables) if found and reads_lines else ""

    def find_value(self, mistake: Exception) -> str:
        """Return where a value is that the question takes for the name of a column."""
        found = _MISSING_COLUMN.match(str(mistake))
        if not found:
            return ""
        places = [(table.name, column.name) for table in self.tables for column in table.columns]
        for table_name, column_name in places:
            name = quote(column_name)
            where = f"FROM {quote(table_name)} WHERE {name} = ? COLLATE NOCASE LIMIT 1"
            with suppress(sqlite3.Error):
                row = self.db.execute(f"SELECT {name} {where}", (found[1],)).fetchone()  # noqa: S608 (quoted)
                if row:
                    value = str(row[0]).replace("'", "''")
                    return f"\nFor the rows of {value}: WHERE {show_name(column_name)} = '{value}'"
        return ""

    def _add_tables(self, text: str, kind: str, name: str) -> list[Table]:
        tables = find_tables(text, kind, name)
        for table in tables:
            _fill(self.db, table, self.sql, self.amounts, self.dates)
        self.tables += tables
        self.size += len(text)
        self.is_ascii &= text.isascii()
        return tables

    def _add_lines(self, name: str, lines: Iterator[str]) -> None:
        sql = f"INSERT INTO {quote(name)} VALUES (?, ?)"  # noqa: S608 (quoted)
        self.db.executemany(sql, enumerate(lines, 1))

    def _add_names(self, table: str, names: Iterable[str]) -> None:
        """Let a question call *table* by other names too, except by one that has a meaning."""
        for name in names:
            self.names.add(name.lower())
            with suppress(sqlite3.Error, ValueError):
                view = f"CREATE VIEW {quote(name)} AS SELECT * FROM {quote(table)}"  # noqa: S608
                self.db.execute(view)

    def execute(self, sql: str, find_other: FindOther) -> tuple[sqlite3.Cursor, str, set[str]]:
        """Run *sql*, and add each file whose name it uses as a table.

        Returns:
            The rows, the question with the names of files in quotes, and the tables that it reads.
        """
        self.amounts.keeps_units_apart = keeps_units_apart(sql) or only_adds_up(sql)
        self.amounts.quoted = frozenset(_QUOTED.findall(sql))
        tried: set[str] = set()
        while True:
            used = _limit(self.db, self.size, is_ascii=self.is_ascii and sql.isascii())
            try:
                if sys.version_info < (3, 12):  # See _limit.
                    self.db.execute(f"EXPLAIN {write_backticks(sql)}")
                return self.db.execute(sql), sql, used
            except sqlite3.OperationalError as exc:
                _, is_missing, name = str(exc).partition(_MISSING_TABLE)
                if not is_missing or name.lower() in tried:
                    raise
                if name.lower() in self.unreadable:
                    raise QueryError(f"The file {_NO_TABLE}", self.describe()) from exc
                _lift_limits(self.db)
                if name.lower() not in self.names:
                    other = find_other(name)
                    if other is None:
                        raise
                    self.add_other(other)
                tried.add(name.lower())
                sql = _put_in_quotes(sql, name)

    def compare_answers(self, finding: Finding) -> str:
        """Return what to change if SQLite compares amounts or dates letter by letter."""
        finding = replace(finding, sql=stop_the_clock(finding.sql, datetime.now(UTC)))
        return next(filter(None, (self._compare(finding, find) for find in CHECKS)), "")

    def _compare(self, finding: Finding, find: Check) -> str:
        """Return what one of the checks finds, or nothing if it takes too long.

        A check can change the question, so SQLite may not run it, although it runs the question.
        """
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as other:
            desk = _Desk(other, amounts=self.amounts, dates=self.dates)

            def _begin() -> None:
                _limit(desk.db, self.size, is_ascii=self.is_ascii and finding.sql.isascii())
                _stop_after(_SECONDS_FOR_A_CHECK, desk.db, self.db)

            try:
                return find(self.db, other, finding, _begin)
            except sqlite3.OperationalError as exc:
                if "user-defined function" in str(exc):
                    raise  # Such as to_date, which can't tell what a date of the file means.
                if "interrupted" not in str(exc):
                    logger.warning("%s couldn't check a question: %s", find.__name__, exc)
                return ""  # Too much work for a check. The question itself can be a quick one.
            finally:
                _stop_after(MOST_SECONDS, self.db)

    def describe(self) -> str:
        others = (f"{show_name(name)} (number, text)" for name in self.line_tables)
        return "\n".join([*(table.describe() for table in self.tables), *others])


def _put_in_quotes(sql: str, name: str) -> str:
    """Put the name of a file in quotes, because ``FROM a.csv`` is the table csv of a schema a."""

    def _replace(match: re.Match[str]) -> str:
        return quote(name) if match[1] else match[0]

    pattern = rf"{_IN_QUOTES}|(?<![\w.])({re.escape(name)})(?![\w.])"
    return re.sub(pattern, _replace, sql, flags=re.IGNORECASE) if "." in name else sql


def _fill(
    db: sqlite3.Connection, table: Table, question: str, amounts: AmountReader, dates: DateReader
) -> None:
    kinds = ", ".join(f"{quote(column.name)} {choose_kind(column)}" for column in table.columns)
    db.execute(f"CREATE TABLE {quote(table.name)} ({kinds})")
    for column in table.columns:
        amounts.learn_units(show_name(column.name), column.writing)
        if column.is_date:
            dates.learn_orders(column.dates)
        dates.offsets |= column.dates.offsets
    places = ", ".join("?" * len(table.columns))
    sql = f"INSERT INTO {quote(table.name)} VALUES ({places})"  # noqa: S608 (quoted)
    db.executemany(sql, _note_cells(table, question, amounts, dates))
    if ":" in question:  # As in to_number(ende, 'h:mm').
        for column in filter(lambda each: each.is_number, table.columns):
            cells = db.execute(f"SELECT DISTINCT {quote(column.name)} FROM {quote(table.name)}")  # noqa: S608 (quoted)
            amounts.pointed_times |= find_times_in_numbers(column, {cell for (cell,) in cells})


def _note_cells(
    table: Table, sql: str, amounts: AmountReader, dates: DateReader
) -> Iterator[list[str | None]]:
    """Yield the cells of each row, and tell *amounts* and *dates* how each column writes them."""
    dated = [(n, column) for n, column in enumerate(table.columns) if column.is_date]
    places = [(n, column) for n, column in enumerate(table.columns) if column.amount]
    names = "" if asks_for_all_columns(sql) else sql.lower()
    asked = [each for each in places if not names or each[1].name.lower() in names]
    timed = {n for n, column in asked if column.writing.has_times and not column.has_pointed_clocks}
    units = {n: column.writing.only_unit for n, column in asked if column.writing.has_plain}
    for row in read_cells(table):
        for place, column in places:
            if (cell := row[place]) and place in timed:
                amounts.learn_time(cell, column.writing)
            if cell:
                amounts.learn(cell, column.decimal)
                if place in units:
                    amounts.learn_plain(cell, units[place])
        for place, column in dated:
            if (cell := row[place]) and column.dates.has_open_dates:
                dates.learn(cell, column.dates)
        yield row


def _limit(db: sqlite3.Connection, size: int, *, is_ascii: bool) -> set[str]:
    """Allow nothing but reading the tables, for a limited time.

    Args:
        db: The database with the tables.
        size: How many characters the files have. A value can't be much larger than that.
        is_ascii: Whether they only have the letters from A to Z.

    Returns:
        A set that gets the name of each table that a question reads.
    """
    used: set[str] = set()
    add_text_functions(db, is_ascii=is_ascii)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, max(_LEAST_VALUE_BYTES, 4 * size))
    db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    if sys.version_info >= (3, 12):
        # Otherwise a mistyped name in double quotes is a text, and its sum is 0 (BB-983).
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
    _stop_after(MOST_SECONDS, db)

    def _authorize(action: int, table: str | None, name: str | None, *_where: object) -> int:
        if action == sqlite3.SQLITE_READ and table:
            used.add(table.lower())
        is_function = action == sqlite3.SQLITE_FUNCTION and name != "load_extension"
        is_allowed = is_function or action in _ALLOWED_ACTIONS
        return sqlite3.SQLITE_OK if is_allowed else sqlite3.SQLITE_DENY

    db.set_authorizer(_authorize)
    return used


def _stop_after(seconds: float, *databases: sqlite3.Connection) -> None:
    """Interrupt what the databases do some time from now."""
    end = monotonic() + seconds
    for db in databases:
        db.set_progress_handler(lambda: monotonic() > end, _STEPS_BETWEEN_CHECKS)


def _lift_limits(db: sqlite3.Connection) -> None:
    """Allow adding another file."""
    db.set_authorizer(None)
    db.set_progress_handler(None, 0)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MOST_VALUE_BYTES)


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


def _show_cell(value: object) -> str:
    text = " ".join(write_value(value).split())
    return text if len(text) <= _MOST_CELL_CHARS else f"{text[:_MOST_CELL_CHARS]}..."


def _explain(exc: Exception) -> str:
    detail = str(exc)
    if "interrupted" in detail:
        return f"The question took longer than {MOST_SECONDS:g} seconds. {ASK_FOR_LESS}"
    if "not authorized" in detail or "prohibited" in detail:
        return "Only a SELECT that reads the tables works here. This tool changes nothing."
    if "user-defined function" in detail:
        return (
            "split_part(text, ',', 2) gives the second part of a text, so its third value has to "
            "be a whole number. To change signs in a text, use REPLACE."
        )
    if detail.startswith(_MISSING_TABLE):
        return (
            f"{detail}. The tables are named below. Another text file or table of the same "
            'folder is a table by its name in double quotes, such as "prices.csv".'
        )
    if _UNKNOWN_DATE_FUNCTION.match(detail):
        return (
            f"{detail}. to_date(x) reads a date in any form and gives '2026-02-28', which "
            "strftime, date, and julianday can read."
        )
    return detail
