"""Find dates and times that SQLite's own functions can't read, or read in another zone.

They only know ``2026-02-28`` and ``08:15``. For ``8:15`` and ``20260228`` they have no value, so
such rows would be missing in the answer. A number is a day to them, so 8.25 hours are one of the
year 4713 before Christ.
"""

from __future__ import annotations

import re
import sqlite3
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._date_forms import read_date
from hachi.tools._dates import write_out_date
from hachi.tools._file_table import quote, show_name
from hachi.tools._parts_of_amounts import read_whole
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from hachi.tools._amounts import Value
    from hachi.tools._dates import DateReader
    from hachi.tools._file_table import Column, Table
    from hachi.tools._table_questions import Finding

_NO_VALUE = (
    "{function}(...) has no value for {cell!r}, because SQLite's own functions only read dates "
    "such as '2026-02-28' and times such as '08:15'. Use {advice}."
)
_IN_UTC = (
    "The times in {name} are in different zones ({zones}). {function}(...) gives the time in UTC, "
    "and that changes the answer here. For the time that is written there, use "
    "substr(to_date({name}), 1, 19) in it. For UTC, add '+0 hours', as in "
    "date(to_date({name}), '+0 hours')."
)
_ARE_HOURS = (
    "{function}(...) takes a number for a day, and {number:.6g} is a number of hours here. Write "
    "{function}({better}), or calculate with the hours alone."
)
_READS_THE_NUMBER = re.compile(r"'\s*(?:unixepoch|julianday|auto)\s*'", re.IGNORECASE)
_MOST_HOURS = 48  # As a day, that is far before every date that SQLite can show.
_FUNCTION = re.compile(r"\b(strftime|date|time|datetime|julianday|unixepoch)\s*\(", re.IGNORECASE)
_SHOWS_A_TIME = frozenset({"strftime", "date", "time", "datetime"})
_IN_QUOTES = re.compile(r"'(?:[^']|'')*'")
_LOOKS_FOR_GAPS = re.compile(r"\s*is\b", re.IGNORECASE)
_HAS_A_DIGIT = "GLOB '*[0-9]*'"


class _Call(NamedTuple):
    """A call of a date function, with where the values that it gets begin and end."""

    function: str
    start: int
    begin: int
    end: int
    inside: str


def find_unread_dates(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if SQLite can't read what a date function gets, or reads it as UTC.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long this can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    calls = list(_read_calls(finding.sql))
    if not calls or IS_RANDOM.search(finding.sql):
        return ""
    limit()
    for number, call in enumerate(calls):
        if hours := _find_hours(db, finding.sql, call, number):
            return hours
    for call in calls:
        for table in finding.used_tables:
            columns = [column for column in table.columns if _names(call.inside, column)]
            cells = _find_unread(db, call, table, columns) if columns else ()
            for column, cell in zip(columns, cells, strict=False):
                if advice := _advise(finding.dates, column, str(cell), columns):
                    return _NO_VALUE.format(function=call.function, cell=str(cell), advice=advice)
    return _find_other_zones(db, finding, calls)


def _read_calls(sql: str) -> Iterator[_Call]:
    code = _IN_QUOTES.sub(lambda found: "'" + "_" * (len(found[0]) - 2) + "'", sql)
    for found in _FUNCTION.finditer(code):
        depth, end = 1, found.end()
        while depth and end < len(code):
            depth += {"(": 1, ")": -1}.get(code[end], 0)
            end += 1
        if not _LOOKS_FOR_GAPS.match(code, end):  # date(x) IS NULL finds what is no date.
            inside = sql[found.end() : end - 1]
            yield _Call(found[1].lower(), found.start(), found.end(), end - 1, inside)


def _find_hours(db: sqlite3.Connection, sql: str, call: _Call, number: int) -> str:
    """Return what to change if a date function gets hours, or an empty text."""
    first, rest = _split_values(call)
    if "to_number" not in sql.lower() or _READS_THE_NUMBER.search(call.inside[rest:]):
        return ""
    seen: list[float] = []

    def _see(value: Value) -> Value:
        if isinstance(value, (int, float)) and 0 < value < _MOST_HOURS and not seen:
            seen.append(value)
        return value

    # Each call gets its own, because SQLite can't replace one while a question is open.
    function, value = f"_look_at_hours_{number}", call.inside[first:rest]
    db.create_function(function, 1, _see)
    begin, end = call.begin + first, call.begin + rest
    try:
        for _row in db.execute(f"{sql[:begin]} {function}({value}) {sql[end:]}"):
            if seen:
                break
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise
        return ""  # Behind a UNION, an ORDER BY has to be the same as what it sorts.
    if not seen:
        return ""
    before, behind = call.inside[:first].strip(), call.inside[rest:]
    better = f"{before} ({value.strip()}) * 3600, 'unixepoch'{behind}".strip()
    return _ARE_HOURS.format(function=call.function, number=seen[0], better=better)


def _split_values(call: _Call) -> tuple[int, int]:
    """Return where the value with the date begins and ends in a call."""
    code = _IN_QUOTES.sub(lambda found: "'" + "_" * (len(found[0]) - 2) + "'", call.inside)
    depth, commas = 0, []
    for place, sign in enumerate(code):
        depth += {"(": 1, ")": -1}.get(sign, 0)
        if sign == "," and not depth:
            commas.append(place)
    skipped = 1 if call.function == "strftime" else 0  # Its first value is the form.
    ends = [-1, *commas, len(code), len(code)]
    return min(ends[skipped] + 1, len(code)), ends[skipped + 1]


def _names(inside: str, column: Column) -> bool:
    code = _IN_QUOTES.sub("''", inside)
    return bool(re.search(write_pattern(column.name), code, re.IGNORECASE))


def _find_unread(
    db: sqlite3.Connection, call: _Call, table: Table, columns: list[Column]
) -> tuple[object, ...]:
    """Return the first cells with digits for which a call has no value, or nothing."""
    if "to_date" in call.inside.lower() or "select" in call.inside.lower():
        return ()
    inside = call.inside
    for column in columns:
        inside = re.sub(write_pattern(column.name), quote(column.name), inside, flags=re.IGNORECASE)
    names = ", ".join(quote(column.name) for column in columns)
    have_digits = " AND ".join(f"{quote(column.name)} {_HAS_A_DIGIT}" for column in columns)
    sql = (
        f"SELECT {names} FROM {quote(table.name)} "  # noqa: S608 (quoted)
        f"WHERE {have_digits} AND {call.function}({inside}) IS NULL LIMIT 1"
    )
    try:
        cells: tuple[object, ...] | None = db.execute(sql).fetchone()
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise
        return ()  # It also uses what only the whole question knows.
    return cells or ()


def _advise(dates: DateReader, column: Column, cell: str, columns: list[Column]) -> str:
    """Return how to get the value of a cell that SQLite can't read, or nothing."""
    name = show_name(column.name)
    whole = read_whole(cell.strip()) if ":" in cell else None
    if whole:
        use = f"to_number({name}), which is {whole.number:.6g} hours for {cell!r}"
        days = [show_name(each.name) for each in columns if each.is_date]
        together = f"julianday(to_date({days[0]})) + to_number({name}) / 24.0" if days else ""
        return f"{use}, or {together} for a day with its time" if together else use
    # to_date itself would add a remark about a cell such as 12a.
    text = write_out_date(cell.strip())
    reading = read_date(text)
    day = dates.find_date(text, column.dates.find_order(reading.sign) if reading else None)
    is_known = day and day != cell
    return f"to_date({name}), which is {day!r} for {cell!r}" if is_known else ""


def _find_other_zones(db: sqlite3.Connection, finding: Finding, calls: list[_Call]) -> str:
    """Return what to change if the answer is another one with the times as they are written."""
    columns = [column for table in finding.used_tables for column in table.columns]
    for column in columns:
        if len(column.dates.offsets) < len(("+01:00", "+02:00")):
            continue
        name, sql, shown = write_pattern(column.name), finding.sql, ""
        alone = re.compile(
            rf"(?:'[^']*'\s*,)?\s*(?P<time>to_date\s*\(\s*{name}\s*\)|{name})\s*", re.IGNORECASE
        )
        for call in reversed(calls):
            found = alone.fullmatch(call.inside)
            if found and call.function in _SHOWS_A_TIME:
                shown = call.function
                written = f"substr(to_date({quote(column.name)}), 1, 19)"
                start, end = call.begin + found.start("time"), call.begin + found.end("time")
                sql = sql[:start] + written + sql[end:]
        if not shown:
            continue
        rows = show_rows(db.execute(finding.sql)), show_rows(db.execute(sql))
        if not are_same(*rows, is_ordered="order by" in sql.lower()):
            zones = ", ".join(sorted(column.dates.offsets))
            return _IN_UTC.format(name=show_name(column.name), zones=zones, function=shown)
    return ""
