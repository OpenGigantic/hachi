"""Find questions that compare a day with the same day written with a time.

An export can have ``2026-02-28 00:00:00`` for a day, or ``2026-02-28T09:30``. For SQLite these
are texts, so the first one is above ``2026-02-28``, and no ``=`` finds it. The question runs again
with an order that knows that they are the same moment.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._date_forms import DAY_FIRST
from hachi.tools._file_table import quote, show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import IS_RANDOM, are_same, copy_table, copy_the_rest, show_rows
from hachi.tools._select_items import WORD

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator

    from hachi.tools._amounts import Value
    from hachi.tools._file_table import Column
    from hachi.tools._table_questions import Finding

_ARE_THE_SAME = (
    "SQLite compares dates as texts, so {time!r} isn't the same as {other!r} and comes {place} "
    "it, and that changes the answer here. Use date(...) on both sides to compare days, as in "
    "date({name}), or datetime(...) on both sides to compare moments."
)
_MOMENT = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:([ T])([0-9]{2}:[0-9]{2})(:[0-9]{2})?(?:\.([0-9]+))?)?"
)
_COMPARES = re.compile(
    r"[<>=]|\b(?:in|is|between|case|min|max|join|order|group|distinct|union|except|intersect)\b",
    re.IGNORECASE,
)
_GIVES_DATES = frozenset({"to_date", "date", "datetime"})
_SAME = "same_moment"


def find_days_beside_times(
    db: sqlite3.Connection,
    other: sqlite3.Connection,
    finding: Finding,
    limit: Callable[[], object],
) -> str:
    """Return what to change if a question misses that a day and its first moment are the same.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables with the other order.
        finding: The question.
        limit: Limits how long the second answer can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    dates = [column for table in finding.used_tables for column in table.columns if column.is_date]
    if not dates or not _COMPARES.search(finding.sql) or IS_RANDOM.search(finding.sql):
        return ""
    pair = _find_pair(db, finding)
    if not pair:
        return ""
    other.create_collation(_SAME, _compare)
    for table in finding.tables:
        copy_table(db, other, table, _find_kind)
    copy_the_rest(db, other, finding)
    limit()
    whole = _write_order(finding.sql)
    is_ordered = "order by" in finding.sql.lower() and "T" in "".join(pair[1:])
    if are_same(_show(db.execute(finding.sql)), _show(other.execute(whole)), is_ordered=is_ordered):
        return ""
    column, time, text = pair
    name = show_name(column.name) if _is_plain(column) else f"to_date({show_name(column.name)})"
    place = "behind" if time > text else "before"
    return _ARE_THE_SAME.format(time=time, other=text, place=place, name=name)


def _find_pair(db: sqlite3.Connection, finding: Finding) -> tuple[Column, str, str] | None:
    """Return two texts for one moment, first that of a column, or None if there can't be any."""
    seen: dict[str, tuple[Column | None, str]] = {}
    for each in read_quoted_texts(finding.sql):
        if _MOMENT.fullmatch(each.text):
            seen.setdefault(_read_moment(each.text), (None, each.text))
    calls = {word[0].lower() for word in WORD.finditer(finding.sql)} & _GIVES_DATES
    for table in finding.used_tables:
        for column in table.columns:
            if not column.is_date or not (_is_plain(column) or "to_date" in calls):
                continue
            cells = f"SELECT DISTINCT {quote(column.name)} FROM {quote(table.name)}"  # noqa: S608 (quoted)
            for (cell,) in db.execute(cells):
                text = cell if _is_plain(column) else finding.dates.find_date(cell or "", DAY_FIRST)
                if not isinstance(text, str) or not _MOMENT.fullmatch(text):
                    continue
                moment = _read_moment(text)
                _, before = seen.setdefault(moment, (column, text))
                if before != text:
                    return column, text, before
                if calls and text != moment[:10] and moment.endswith(" 00:00:00"):
                    return column, text, moment[:10]
    return None


def _is_plain(column: Column) -> bool:
    """Return whether SQLite's own functions can read the dates of a column."""
    return not column.dates.example or bool(_MOMENT.fullmatch(column.dates.example))


def _find_kind(column: Column) -> tuple[str, None] | None:
    return (f"TEXT COLLATE {_SAME}", None) if column.is_date else None


def _read_moment(text: str) -> str:
    """Return a day or a time of a day with its seconds, and each other text as it is."""
    found = _MOMENT.fullmatch(text)
    if not found:
        return text
    day, _, clock, seconds, rest = found.groups()
    part = (rest or "").rstrip("0")
    return f"{day} {clock or '00:00'}{seconds or ':00'}{'.' if part else ''}{part}"


def _compare(first: str, second: str) -> int:
    one, two = _read_moment(first), _read_moment(second)
    return (one > two) - (one < two)


def _write_order(sql: str) -> str:
    """Return a question that compares what it gets from functions for dates in the same way."""
    words = [word for word in WORD.finditer(sql) if not word[0].startswith(("--", "/*"))]
    open_calls: list[bool] = []
    parts, done = [], 0
    names = ["", *(word[0].lower() for word in words)]
    for name, word in zip(names, words, strict=False):
        if word[0] == "(":
            open_calls.append(name in _GIVES_DATES)
        elif word[0] == ")" and open_calls and open_calls.pop():
            parts += [sql[done : word.end()], f" COLLATE {_SAME}"]
            done = word.end()
    return "".join([*parts, sql[done:]])


def _show(rows: Iterator[tuple[Value, ...]]) -> Iterator[tuple[str, ...]]:
    return (tuple(map(_read_moment, row)) for row in show_rows(rows))
