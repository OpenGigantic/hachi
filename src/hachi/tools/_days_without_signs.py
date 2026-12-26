"""Find questions that compare a day such as ``20250110`` with a date such as ``2025-01-05``.

Many programs export days without signs. For SQLite, such a day is a number, and every number is
below every text, so ``day > '2025-01-05'`` finds nothing. Order numbers can look the same. So the
values that are compared tell, and not the names of the columns.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from itertools import chain
from typing import TYPE_CHECKING

from hachi.tools._column_uses import find_meanings
from hachi.tools._compared_values import find_comparisons
from hachi.tools._date_forms import DAY_FIRST, MONTH_FIRST, read_date
from hachi.tools._dates import write_out_date
from hachi.tools._file_table import quote
from hachi.tools._operands import put_around
from hachi.tools._second_answer import IS_RANDOM, changes_the_answer
from hachi.tools._select_items import WORD, unquote

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from hachi.tools._amounts import Value
    from hachi.tools._column_uses import Meanings
    from hachi.tools._date_forms import Order
    from hachi.tools._dates import DateReader
    from hachi.tools._file_table import Column, Table
    from hachi.tools._table_questions import Finding

_CANT_COMPARE = (
    "SQLite can't compare the day {day} with a date such as {date!r}, and that changes the answer "
    "here. Use {advice}."
)
_GIVES_A_DATE = frozenset({"to_date", "strftime", "date", "datetime"})
_GIVES_A_DATE |= {"current_date", "current_timestamp"}
_IN_ORDER = re.compile(r"[12][0-9]{3}-[01][0-9](?![0-9])")  # Also '2025-01%' behind LIKE.
_CELLS_TO_LOOK_AT = 1_000
_IS_CONSTANT = re.compile(r"'(?:[^']|'')*'|[0-9]+")


@dataclass(slots=True)
class _Look:
    """Notes what arrives at some places of a question.

    Attributes:
        reader: What reads the dates of the files.
        order: What comes first in a date that can be two days.
        days: The first day without signs at each place.
        dates: The first other date there.
        others: The places with something else that has digits, such as an order number.
    """

    reader: DateReader
    order: Order = DAY_FIRST
    days: dict[int, str] = field(default_factory=dict)
    dates: dict[int, str] = field(default_factory=dict)
    others: set[int] = field(default_factory=set)

    def note(self, place: int, value: Value) -> Value:
        """Pass on a value."""
        text = str(value).strip()
        if value is None or not any(map(str.isdigit, text)):
            return value
        if _is_a_day(text):
            self.days.setdefault(place, text)
        elif isinstance(value, str) and _is_a_date(text):
            self.dates.setdefault(place, text)
        else:
            self.others.add(place)
        return value

    def write(self, _place: int, value: Value) -> Value:
        """Return a date in the form that SQLite can compare, and any other value as it is."""
        text = str(value).strip()
        if _IN_ORDER.match(text):
            return value
        text = write_out_date(text)
        return self.reader.find_date(text) or self.reader.find_date(text, self.order) or value

    def is_mixed(self, places: Iterable[int]) -> bool:
        """Return whether days without signs meet other dates at some places, and nothing else."""
        around = set(places)
        has_both = around & self.days.keys() and around & self.dates.keys()
        return bool(has_both) and not around & self.others


def find_days_without_signs(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a question compares a day without signs with another date.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long this can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    groups = _find_comparisons_with_days(db, finding)
    if not groups or IS_RANDOM.search(sql):
        return ""
    places = {span: place for place, span in enumerate(dict.fromkeys(chain(*groups)))}
    look = _Look(finding.dates)
    db.create_function("look_at_day", 2, look.note, deterministic=True)
    db.create_function("write_day", 2, look.write)
    limit()
    try:
        for _row in db.execute(put_around(sql, places, "look_at_day")):
            pass
        mixed = [group for group in groups if look.is_mixed(places[span] for span in group)]
        spans = {span: places[span] for span in chain(*mixed)}
        better = put_around(sql, spans, "write_day")
        for look.order in (DAY_FIRST, MONTH_FIRST) if mixed else ():
            if changes_the_answer(db, sql, better):
                return _explain(sql, spans, look)
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise
    return ""  # Also if the question tells about its own mistake.


def _find_comparisons_with_days(
    db: sqlite3.Connection, finding: Finding
) -> list[list[tuple[int, int]]]:
    """Return where a question compares what can be a day without signs with another date."""
    places = [(table, column) for table in finding.used_tables for column in table.columns]
    dates = find_meanings(finding, [column for _, column in places if column.is_date])

    def _can_be(span: tuple[int, int], meanings: Meanings, is_meant: Callable[[str], bool]) -> bool:
        text = finding.sql[slice(*span)]
        if _IS_CONSTANT.fullmatch(text):
            return is_meant(text.strip("'"))
        words = {unquote(word).lower() for word in WORD.findall(text)}
        is_written = meanings is dates and not words.isdisjoint(_GIVES_A_DATE)
        return is_written or any(map(meanings.get, words))

    found = find_comparisons(finding.sql)
    if not (groups := [each for each in found if any(_can_be(x, dates, _is_a_date) for x in each)]):
        return []
    days = [column for table, column in places if column.numbers and _has_days(db, table, column)]
    meanings = find_meanings(finding, days)
    return [each for each in groups if any(_can_be(x, meanings, _is_a_day) for x in each)]


def _has_days(db: sqlite3.Connection, table: Table, column: Column) -> bool:
    """Return whether one of the first cells of a column is a day without signs."""
    source = f"{quote(table.name)} LIMIT {_CELLS_TO_LOOK_AT}"
    cells = db.execute(f"SELECT {quote(column.name)} FROM {source}")  # noqa: S608 (quoted)
    return any(_is_a_day(str(cell)) for (cell,) in cells)


def _is_a_day(text: str) -> bool:
    day = write_out_date(text)
    return day != text and read_date(day) is not None


def _is_a_date(text: str) -> bool:
    return bool(_IN_ORDER.match(text)) or read_date(text) is not None


def _explain(sql: str, spans: dict[tuple[int, int], int], look: _Look) -> str:
    """Return what to change at the places whose dates SQLite can't compare."""
    advice = {}
    for span, place in sorted(spans.items()):
        text = sql[slice(*span)]
        cell = look.days.get(place) or look.dates.get(place, "")
        day = str(look.write(place, cell))
        if day == cell:
            continue
        if not _IS_CONSTANT.fullmatch(text):
            advice[text] = f"to_date({text}), which is {day!r} for {cell!r}"
            continue
        written = write_out_date(cell)
        orders = (None,) if look.reader.find_date(written) else (DAY_FIRST, MONTH_FIRST)
        days = [look.reader.find_date(written, order) for order in orders]
        advice[text] = f"{' or '.join(map(repr, days))} instead of {text}"
    first = next(look.days[place] for place in spans.values() if place in look.days)
    other = next(look.dates[place] for place in spans.values() if place in look.dates)
    return _CANT_COMPARE.format(day=first, date=other, advice=", and ".join(advice.values()))
