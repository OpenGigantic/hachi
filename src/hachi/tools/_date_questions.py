"""Find out whether a question compares dates such as ``28.02.2026`` letter by letter.

SQLite can only sort and compare dates that are written like ``2026-02-28``. So the question also
runs on a copy whose dates are written like that. If both answers are the same, the letters did no
harm, and the question is answered.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._column_uses import KEEPS_THE_VALUE, find_meanings, find_uses
from hachi.tools._date_forms import DAY_FIRST, MONTH_FIRST
from hachi.tools._file_table import choose_kind, quote, show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import COMPARES_ALL, IS_RANDOM, are_same, copy_the_rest
from hachi.tools._select_items import WORD, asks_for_all_columns

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Collection, Iterator, Sequence

    from hachi.tools._amounts import Value
    from hachi.tools._column_uses import Meanings, Uses
    from hachi.tools._date_forms import Order
    from hachi.tools._dates import DateReader
    from hachi.tools._file_table import Column, Table
    from hachi.tools._quoted_texts import QuotedText
    from hachi.tools._table_questions import Finding

_BY_LETTERS = (
    "Dates such as {example!r} are texts for SQLite. It compares them letter by letter, and that "
    "changes the answer here. Use {advice}"
)
_JOIN_WITH_ON = " Join with ON, because NATURAL and USING compare the texts."
_OTHER_FORM = (
    "The dates here are compared as texts such as '2026-02-28', so write {day} instead of {text!r}."
)
_NO_DATE_FIRST = (
    "{text!r} in {name} is no date, and DESC puts it first. Use to_date({name}), which has no "
    "value there."
)
_OR = " or "
_READS_DATES = frozenset({"to_date", "strftime", "date", "time", "datetime", "julianday"})
_TAKES_THE_LAST = re.compile(r"\border\s+by\b.*\bdesc\b.*\blimit\b", re.IGNORECASE | re.DOTALL)
_JOINS_BY_NAME = re.compile(r"\b(?:natural|using)\b", re.IGNORECASE)
_READ_BY_FORM = re.compile(r"\bto_date\s*\(\s*(?:[^(),\"]|\"[^\"]*\")+,\s*'([^']*)'", re.IGNORECASE)


class _OtherForm(NamedTuple):
    """A date in a question that isn't written like ``2026-02-28``.

    Attributes:
        text: The date.
        day: What to write instead, in quotes. That is one of two if it can be two days.
        columns: What it is compared with, unless a function reads that as a date.
    """

    text: str
    day: str
    columns: frozenset[str]


def find_misread_dates(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if the dates give another answer than their letters, or nothing.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables with the other dates.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    dates = finding.dates
    dated = _find_date_columns(finding)
    texts = _find_other_forms(finding.sql, dates, find_meanings(finding, dated))
    columns, uses = _find_used_columns(finding, dated, is_open=bool(texts))
    if not columns or IS_RANDOM.search(finding.sql):
        return ""
    copy_the_rest(db, other, finding)

    def _is_same(check: _Check) -> bool:
        other.set_authorizer(None)
        for table in finding.tables:
            check.copy(db, other, table, columns)
        limit()
        return check.is_same(db, other)

    # What the question looks at as a text, such as LIKE '%2026', stays as it is.
    places = {place for place, text in texts.items() if text.columns.isdisjoint(uses.as_texts)}
    is_open = any(column.dates.is_open for column in columns)
    is_open = is_open or any(_OR in text.day for text in texts.values())
    orders = _find_orders(finding.sql) if is_open else (None,)
    is_same = all(_is_same(_Check(finding, uses, order, places=places)) for order in orders)
    if not is_same or any(_is_unreadable(db, column, finding.sql) for column in columns):
        return _explain(finding.sql, columns, next(iter(texts.values()), None))
    column = next((each for each in columns if each.dates.other), None)
    has_last_first = uses.is_sorted_by_them and _TAKES_THE_LAST.search(finding.sql)
    if (
        column
        and has_last_first
        and not _is_same(_Check(finding, uses, orders[0], places=places, other=""))
    ):
        return _NO_DATE_FIRST.format(text=column.dates.other, name=show_name(column.name))
    return ""


def _find_date_columns(finding: Finding) -> list[Column]:
    """Return the columns of dates in the tables of a question.

    A question that calls ``to_date`` for a column says itself that there are dates in it, even if
    most of its cells have none.
    """
    tables = finding.tables if COMPARES_ALL.search(finding.sql) else finding.used_tables
    return [
        column
        for table in tables
        for column in table.columns
        if column.is_date or (not column.dates.is_empty and _is_read(column, finding.sql))
    ]


def _find_used_columns(
    finding: Finding, dated: Sequence[Column], *, is_open: bool
) -> tuple[list[Column], Uses]:
    """Return the columns of dates that a question may compare, and what it does with them.

    Args:
        finding: The question.
        dated: The columns of dates.
        is_open: Whether it has a date in another form. Then dates like ``2026-02-28`` matter too.
    """
    compares_all = bool(COMPARES_ALL.search(finding.sql))
    dated = [column for column in dated if column.is_date or is_open]
    is_open = is_open or bool(_TAKES_THE_LAST.search(finding.sql))
    dated = [column for column in dated if column.dates.example or is_open]
    uses = find_uses(finding.sql, find_meanings(finding, dated), _READS_DATES)
    return [each for each in dated if compares_all or each.name.lower() in uses.read], uses


def _find_other_forms(sql: str, dates: DateReader, meanings: Meanings) -> dict[int, _OtherForm]:
    """Return the dates in the quotes of a question that aren't written like ``2026-02-28``.

    Returns:
        Each such text, by its place.
    """
    found = {}
    for each in read_quoted_texts(sql):
        text = each.text
        orders = (None,) if dates.find_date(text) else (DAY_FIRST, MONTH_FIRST)
        days = [dates.find_date(text, order) for order in orders]
        if days[0] and text not in days and _is_beside_a_date(each, meanings):
            is_text = each.function not in _READS_DATES and each.inside not in _READS_DATES
            columns = meanings.get(each.name, frozenset()) if is_text else frozenset()
            day = _OR.join(f"'{day}'" for day in days)
            found[each.found.start()] = _OtherForm(text, day, columns)
    return found


def _is_beside_a_date(each: QuotedText, meanings: Meanings) -> bool:
    """Return whether a text such as ``'2.4.10'`` can be compared with a date.

    It can't beside a column of versions, a function that writes the date in its own way, or in a
    label. If nothing tells, it can.
    """
    if each.inside in _READS_DATES:
        return True
    if "|" in (each.before, each.after):
        return False
    if each.function in _READS_DATES:
        return each.function != "strftime" or each.form.lower().startswith("%y-%m")
    if each.function and each.function not in KEEPS_THE_VALUE:
        return False
    return bool(meanings.get(each.name, True))


def _find_orders(sql: str) -> Sequence[Order]:
    """Return how to read dates that can be two days: as the question says, or in both ways."""
    if found := _READ_BY_FORM.search(sql):
        return (DAY_FIRST if found[1].lower().lstrip("%")[:1] == "d" else MONTH_FIRST,)
    return (DAY_FIRST, MONTH_FIRST)


class _Check:
    """Compares the answer of a question with that on a copy whose dates can be sorted."""

    def __init__(
        self,
        finding: Finding,
        uses: Uses,
        order: Order | None,
        *,
        places: Collection[int],
        other: str | None = None,
    ) -> None:
        """Take the question, and how to read its dates.

        Args:
            finding: The question.
            uses: What it does with the columns of dates.
            order: What comes first in dates that can be two days.
            places: Where the question has dates in another form.
            other: What to write for a text that is no date, or None to keep it.
        """
        self._sql = finding.sql
        self._dates = finding.dates
        self._other = other
        self._places = places
        self._uses = uses
        self._order = order

    def copy(
        self,
        db: sqlite3.Connection,
        other: sqlite3.Connection,
        table: Table,
        columns: Sequence[Column],
    ) -> None:
        """Copy a table from *db* to *other*, with dates that can be sorted in some *columns*."""
        are_dates = [any(column is each for each in columns) for column in table.columns]
        # A question that takes the texts of a column apart needs them as they are. Then only
        # their order goes by the dates.
        are_written = [
            is_date and column.name.lower() not in self._uses.as_texts
            for column, is_date in zip(table.columns, are_dates, strict=True)
        ]
        other.create_collation("day", self._compare)
        kinds = ", ".join(
            f"{quote(column.name)} {'TEXT COLLATE day' if is_date else choose_kind(column)}"
            for column, is_date in zip(table.columns, are_dates, strict=True)
        )
        other.execute(f"DROP TABLE IF EXISTS {quote(table.name)}")
        other.execute(f"CREATE TABLE {quote(table.name)} ({kinds})")
        rows = db.execute(f"SELECT * FROM {quote(table.name)}")  # noqa: S608 (quoted)
        places = ", ".join("?" * len(table.columns))
        other.executemany(
            f"INSERT INTO {quote(table.name)} VALUES ({places})",  # noqa: S608 (quoted)
            (
                [
                    self._write(cell) if is_written else cell
                    for cell, is_written in zip(row, are_written, strict=True)
                ]
                for row in rows
            ),
        )

    def is_same(self, db: sqlite3.Connection, other: sqlite3.Connection) -> bool:
        """Return whether both answers have the same rows, apart from ties at a limit."""
        whole = self._sql if self._uses.is_sorted_by_them else self._sql[: self._uses.limit]
        return any(
            are_same(
                self._show(db.execute(asked)),
                self._show(other.execute(self._rewrite(asked))),
                is_ordered=self._uses.is_sorted_by_them,
            )
            for asked in dict.fromkeys((self._sql, whole))
        )

    def _write(self, cell: Value) -> Value:
        return self._write_text(cell) if isinstance(cell, str) else cell

    def _write_text(self, text: str) -> str:
        return self._dates.find_date(text, self._order) or text

    def _find_place(self, cell: str) -> str:
        """Return a text with the place that a cell has in the order of the dates."""
        found = self._dates.find_date(cell, self._order)
        return found or (cell if self._other is None or cell[:1].isdigit() else self._other)

    def _compare(self, first: str, second: str) -> int:
        one, two = self._find_place(first), self._find_place(second)
        return (one > two) - (one < two)

    def _rewrite(self, sql: str) -> str:
        """Return a question with ``'2026-02-28'`` for the dates that it has in quotes."""
        parts, done = [], 0
        for found in WORD.finditer(sql):
            if found.start() in self._places:
                parts += [sql[done : found.start()], f"'{self._write_text(found[0][1:-1])}'"]
                done = found.end()
        return "".join([*parts, sql[done:]])

    def _show(self, rows: Iterator[tuple[Value, ...]]) -> Iterator[tuple[str, ...]]:
        for row in rows:
            yield tuple(
                f"{cell:.12g}" if isinstance(cell, (int, float)) else repr(self._write(cell))
                for cell in row
            )


def _explain(sql: str, columns: Sequence[Column], text: _OtherForm | None) -> str:
    """Return what to change, or nothing if the question reads all dates with ``to_date``."""
    written = [column for column in columns if column.dates.example]
    bare = [column for column in written if _is_used_bare(column, sql)]
    if not bare and (asks_for_all_columns(sql) or _JOINS_BY_NAME.search(sql)):
        bare = written
    if not bare:
        return _OTHER_FORM.format(text=text.text, day=text.day) if text else ""
    advice = " and ".join(
        dict.fromkeys(column.dates.advise(show_name(column.name)) for column in bare)
    )
    other = f", and write {text.day} instead of {text.text!r}." if text else "."
    other += _JOIN_WITH_ON if _JOINS_BY_NAME.search(sql) else ""
    return _BY_LETTERS.format(example=bare[0].dates.example, advice=advice) + other


def _is_read(column: Column, sql: str) -> bool:
    """Return whether a question calls ``to_date`` for a column."""
    return _drop_reading(column, sql) != sql


def _drop_reading(column: Column, sql: str) -> str:
    """Return a question without the calls of ``to_date`` for a column."""
    pattern = rf"\bto_date\s*\(\s*{_write_name(column)}\s*[,)]"
    return re.sub(pattern, "", sql, flags=re.IGNORECASE)


def _is_unreadable(db: sqlite3.Connection, column: Column, sql: str) -> bool:
    """Return whether a question gives SQLite's own functions dates that they can't read."""
    if not column.dates.example or not re.search(
        rf"\b(?:strftime\s*\(\s*'[^']*'\s*,|(?:date|time|datetime|julianday)\s*\()"
        rf"\s*{_write_name(column)}\s*[,)]",
        sql,
        re.IGNORECASE,
    ):
        return False
    (day,) = db.execute("SELECT date(?)", (column.dates.example,)).fetchone()
    return day is None


def _write_name(column: Column) -> str:
    """Return a pattern for a column, also with its table in front."""
    return rf"(?:\w+\s*\.\s*)?[\"`\[]?{_escape(column)}[\"`\]]?"


def _escape(column: Column) -> str:
    """Return a pattern for the name of a column, whose quotes are doubled inside of quotes."""
    names = {column.name, column.name.replace('"', '""')}
    return f"(?:{'|'.join(map(re.escape, sorted(names)))})"


def _is_used_bare(column: Column, sql: str) -> bool:
    """Return whether a question names a column outside of ``to_date``."""
    rest = _drop_reading(column, sql)
    return bool(re.search(rf"(?<!\w){_escape(column)}(?!\w)", rest, re.IGNORECASE))
