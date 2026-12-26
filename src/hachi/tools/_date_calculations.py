"""Find calculations with dates and times, of which SQLite takes only the first number.

For it, ``'2026-03-02' - '2026-02-10'`` is 2026 - 2026, so 0 and not 20 days, and a date + 14 is
2040. Other databases count days there. Whether a value is a date can't be told from the question,
so it runs once with a function around each value that it calculates with.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.tools._column_uses import find_meanings
from hachi.tools._date_forms import read_date
from hachi.tools._operands import find_operations, put_around
from hachi.tools._select_items import WORD, unquote

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from hachi.tools._amounts import Value
    from hachi.tools._file_table import Column
    from hachi.tools._operands import Operation
    from hachi.tools._table_questions import Finding

_MISTAKE = "SQLite calculates with the first number of a date or time, here {number} for {text!r}. "
_NO_VALUE = "{text} has no value, because SQLite reads only dates such as '2026-02-28'. "
_DAYS = (
    "For the days between two dates, use julianday({left}) - julianday({right}), and for the "
    "years, strftime('%Y', {left}) - strftime('%Y', {right})."
)
_HOURS = (
    "For the hours between two times, use (strftime('%s', {left}) - strftime('%s', {right})) / "
    "3600.0."
)
_LATER = (
    "For a date that is some days later or earlier, use {function}({date}, {days}), and for the "
    "year, strftime('%Y', {date})."
)
_AVERAGE = "For the day in the middle, use date(avg(julianday({date})))."
_BACKWARDS = "To begin with the last one, use ORDER BY {date} DESC."
_MONTHS = "The number of a month is strftime('%Y', date) * 12 + strftime('%m', date)."
_IN_GENERAL = "strftime('%Y', {date}) is its year, and julianday({date}) a number of days."
_CLOCK_IN_GENERAL = "Its hours are strftime('%H', {date}) + strftime('%M', {date}) / 60.0."
_IS_ABOUT_DATES = re.compile(
    r"\b(?:to_date|strftime|(?:date)?time|date|current_(?:date|time|timestamp))\b", re.IGNORECASE
)
_IS_MADE_A_NUMBER = re.compile(
    r"\s*(?:to_number|julianday|unixepoch|count|length|abs|round)\s*\(", re.IGNORECASE
)
_IS_A_NUMBER = re.compile(r"[0-9.]+")
_READS_A_DATE = re.compile(r"\s*(?:date|datetime)\s*\(([^,]*)\)\s*", re.IGNORECASE)
_DATE = re.compile(
    r"\s*[12][0-9]{3}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])(?P<time>[ T][0-9].*)?\s*"
)
_MONTH = re.compile(r"\s*[12][0-9]{3}-(?:0[1-9]|1[0-2])\s*")
_CLOCK = re.compile(r"\s*[0-2][0-9]:[0-5][0-9](?::[0-5][0-9](?:\.[0-9]+)?)?\s*")
_FIRST_NUMBER = re.compile(r"\s*[0-9]+(?:\.[0-9]+)?")
_DAY_SIGNS = frozenset("+-")
_FIRST_YEAR, _NO_YEAR = 1000, 3000


@dataclass(frozen=True, slots=True)
class _Operand:
    """A value beside the sign of a calculation.

    Attributes:
        text: How the question writes it.
        value: What it gave, or None if that wasn't looked at.
        is_date: Whether that is a date or a time.
        is_unread: Whether it has no value in any row, as ``date(x)`` for dates such as 5 Jan 2026.
    """

    text: str
    value: Value
    is_date: bool
    is_unread: bool

    @property
    def is_clock(self) -> bool:
        return bool(_CLOCK.fullmatch(str(self.value)))

    @property
    def is_empty(self) -> bool:
        """Whether it has no value in any row."""
        return self.value is None and not _IS_A_NUMBER.fullmatch(self.text)

    @property
    def name(self) -> str:
        """The value as SQLite's own functions for dates can read it."""
        if self.is_unread:
            return _READS_A_DATE.sub(r"to_date(\1)", self.text)
        is_known = any(form.fullmatch(str(self.value)) for form in (_DATE, _MONTH, _CLOCK))
        return self.text if is_known or self.value is None else f"to_date({self.text})"

    def keeps_the_year(self, sign: str) -> bool:
        """Return whether beside this number the year of a date is meant.

        ``2026 - born`` gives an age, and ``born + 0`` the year itself.
        """
        if self.is_date:
            return False
        text = str(self.value if self.value is not None else self.text)
        if not _IS_A_NUMBER.fullmatch(text) or text.count(".") > 1 or text == ".":
            return False
        number = float(text)
        return (sign == "-" and _is_a_year(number)) or number == (0 if sign in "+-" else 1)

    def write_days(self, sign: str) -> str:
        """Return this number of days as ``date`` takes it."""
        if _IS_A_NUMBER.fullmatch(self.text):
            return f"'{sign}{self.text} days'"
        return f"{self.text} || ' days'" if sign == "+" else f"-({self.text}) || ' days'"


@dataclass(frozen=True, slots=True)
class _Calculation:
    """A sign, or a function that adds up the rows, with the values that it got."""

    sign: str
    left: _Operand | None
    right: _Operand | None
    is_sorted: bool


@dataclass(slots=True)
class _Look:
    """Notes the first date or time that each value of a question gives, or else its last value.

    It doesn't hold the question, because the database holds it, and would stay open.
    """

    are_dates: Mapping[int, bool]
    values: dict[int, Value] = field(default_factory=dict)
    dates: set[int] = field(default_factory=set)

    def note(self, place: int, value: Value) -> Value:
        """Pass on a value."""
        if place not in self.dates and value is not None:
            self.values[place] = value
            if isinstance(value, str) and self._is_a_date(place, value):
                self.dates.add(place)
        return value

    def _is_a_date(self, place: int, text: str) -> bool:
        if any(form.fullmatch(text) for form in (_DATE, _MONTH, _CLOCK)):
            return True
        return self.are_dates[place] and read_date(text.strip()) is not None


def find_date_in_a_calculation(
    db: sqlite3.Connection,
    _other: sqlite3.Connection,
    finding: Finding,
    limit: Callable[[], object],
) -> str:
    """Return what to change if a question calculates with dates or times, or an empty text.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long this can take.

    Raises:
        sqlite3.Error: If that takes too long.
    """
    columns = [column for table in finding.used_tables for column in table.columns]
    dates = [column for column in columns if column.is_date]
    if not dates and not _IS_ABOUT_DATES.search(finding.sql):
        return ""
    sql = finding.sql
    numbers = {column.name.lower() for column in columns if column.is_number or column.is_amount}
    operations = [
        each
        for each in find_operations(sql)
        if not all(_is_a_number(sql[slice(*span)], numbers) for span in _list_spans(each))
    ]
    places = {span for each in operations for span in _list_spans(each)}
    asked = {
        span: number
        for number, span in enumerate(sorted(places))
        if not _IS_A_NUMBER.fullmatch(sql[slice(*span)])
    }
    if not asked:
        return ""
    look = _Look(_find_dates(finding, dates, asked))
    db.create_function("look_at_date", 2, look.note, deterministic=True)
    limit()
    try:
        for _row in db.execute(put_around(sql, asked, "look_at_date")):
            pass
    except sqlite3.Error as exc:
        if "interrupted" in str(exc):
            raise
        return ""  # The question tells about its own mistake.

    def read(span: tuple[int, int] | None) -> _Operand | None:
        if not span:
            return None
        text, place = sql[slice(*span)], asked.get(span, -1)
        value = look.values.get(place)
        reads_a_date = look.are_dates.get(place) and _READS_A_DATE.fullmatch(text)
        return _Operand(text, value, place in look.dates, bool(reads_a_date and value is None))

    found = (
        _Calculation(each.sign, read(each.left), read(each.right), each.is_sorted)
        for each in operations
    )
    return next(filter(None, map(_explain, found)), "")


def _list_spans(operation: Operation) -> list[tuple[int, int]]:
    return [span for span in (operation.left, operation.right) if span]


def _find_dates(
    finding: Finding, dates: Collection[Column], asked: Mapping[tuple[int, int], int]
) -> dict[int, bool]:
    """Return for each value of a question whether a column of dates is in it."""
    meanings = find_meanings(finding, dates)
    return {
        number: any(
            meanings.get(unquote(word).lower()) for word in WORD.findall(finding.sql[slice(*span)])
        )
        for span, number in asked.items()
    }


def _is_a_number(value: str, numbers: set[str]) -> bool:
    """Return whether the value in a question can't be a date."""
    name = unquote(WORD.findall(value)[-1]).lower()
    return bool(_IS_A_NUMBER.fullmatch(value) or _IS_MADE_A_NUMBER.match(value) or name in numbers)


def _is_a_year(number: float) -> bool:
    return number.is_integer() and _FIRST_YEAR <= number < _NO_YEAR


def _explain(operation: _Calculation) -> str:
    """Return what to change in one calculation, or an empty text if it has no date."""
    left, right = operation.left, operation.right
    both = [each for each in (left, right) if each]
    date = next((each for each in both if each.is_date), None)
    date = date or next((each for each in both if each.is_unread), None)
    if not date:
        return ""
    if date.is_unread:
        return _NO_VALUE.format(text=date.text) + _advise(operation, date)
    number = _FIRST_NUMBER.match(str(date.value))
    begins_with_a_year = number and _is_a_year(float(number[0]))
    if begins_with_a_year and any(each.keeps_the_year(operation.sign) for each in both):
        return ""
    mistake = _MISTAKE.format(number=number[0].strip() if number else 0, text=date.value)
    return mistake + _advise(operation, date)


def _advise(operation: _Calculation, date: _Operand) -> str:
    """Return how to write a calculation with this *date*."""
    sign, name = operation.sign, date.name
    if _MONTH.fullmatch(str(date.value)):
        return _MONTHS
    if operation.is_sorted:
        return _BACKWARDS.format(date=name)
    if advice := _advise_for_two(operation, date):
        return advice
    if date.is_clock:
        return _CLOCK_IN_GENERAL.format(date=name)
    return (_AVERAGE if sign == "avg" else _IN_GENERAL).format(date=name)


def _advise_for_two(operation: _Calculation, date: _Operand) -> str:
    """Return how to write a difference of dates or a later date, or an empty text."""
    sign, left, right = operation.sign, operation.left, operation.right
    if not left or not right or sign not in _DAY_SIGNS:
        return ""
    other = right if date is left else left
    if sign == "-" and (other.is_date or other.is_empty):
        message = _HOURS if date.is_clock else _DAYS
        return message.format(left=left.name, right=right.name)
    if date.is_clock or (sign == "-" and date is right):
        return ""
    function = "datetime" if ":" in str(date.value) else "date"
    return _LATER.format(function=function, date=date.name, days=other.write_days(sign))
