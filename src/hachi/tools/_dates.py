"""Read the dates in files, and write them as SQLite can sort and compare them: ``2026-02-28``."""

from __future__ import annotations

import re
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from typing import TYPE_CHECKING, Literal, NamedTuple

if TYPE_CHECKING:
    import sqlite3

    from hachi.tools._amounts import Value

DAY_FIRST: Literal["DMY"] = "DMY"
MONTH_FIRST: Literal["MDY"] = "MDY"
Order = Literal["DMY", "MDY"]

_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8}
_MONTHS |= {"sep": 9, "oct": 10, "nov": 11, "dec": 12, "mär": 3, "mrz": 3, "mai": 5, "okt": 10}
_MONTHS |= {"dez": 12}
_MONTH = (
    r"(?P<month>jan(?:uary?)?|feb(?:ruary?)?|mar(?:ch)?|märz?|mrz|apr(?:il)?|may|mai|jun[ei]?"
    r"|jul[yi]?|aug(?:ust)?|sept?(?:ember)?|o[ck]t(?:ober)?|nov(?:ember)?|de[cz](?:ember)?)\.?"
)
_WEEKDAY = (
    r"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+"
    r"|(?:mo|di|mi|do|fr|sa|so|(?:mon|diens|donners|frei|sams|sonn)tag|mittwoch)\.?,?\s+)?"
)
_TIME = (
    r"(?:(?:,?\s+(?:at\s+)?|T)(?P<hour>[0-9]{1,2}):(?P<minute>[0-5][0-9])"
    r"(?::(?P<second>[0-5][0-9])(?:\.[0-9]{1,6})?)?(?:\s?(?P<half>[ap])\.?m\.?)?)?"
)
_YEAR = r"(?P<year>[0-9]{4}|[0-9]{2})"
_TH = r"(?:st|nd|rd|th|\.)?"
_FORMS = tuple(
    re.compile(form + _TIME, re.IGNORECASE)
    for form in (
        # 26-02-28 is no date here, because the year can be the first part of it.
        rf"{_WEEKDAY}(?P<one>[0-9]{{1,2}})(?P<sign>[./-])(?P<two>[0-9]{{1,2}})(?P=sign)"
        rf"(?<!-(?=[0-9]{{2}}(?![0-9]))){_YEAR}",
        r"(?P<year>[0-9]{4})([./-])(?P<two>[0-9]{1,2})\2(?P<one>[0-9]{1,2})",
        rf"{_WEEKDAY}(?P<one>[0-9]{{1,2}}){_TH}[\s-]*(?:of\s+)?{_MONTH},?[\s-]*{_YEAR}",
        rf"{_WEEKDAY}{_MONTH}\s*(?P<one>[0-9]{{1,2}}){_TH},?\s+{_YEAR}",
    )
)
_SORTED = re.compile(
    r"[0-9]{4}-[01][0-9]-[0-3][0-9]"
    r"(?:[T ][0-2][0-9]:[0-5][0-9](?::[0-5][0-9](?:[.,][0-9]{1,9})?)?"
    r"(?:\s?(?:Z|UTC|GMT|[+-][0-9]{2}(?::?[0-9]{2})?))?)?"
)
_MOST_CHARS = 45  # Wednesday, September 28, 2026 at 11:30:00 PM
_FIRST_OF_THE_1900S = 69
_NOON = 12
_MOST_WORDS = 20  # Different ones among the dates of a column, such as TBD, open, and n/a.
_WRONG_FORM = (
    "The second value of to_date says which comes first: 'DMY' for the day, or 'MDY' for the "
    "month. Without it, to_date(date) is mostly enough."
)


class Reading(NamedTuple):
    """The two ways to read a date. One of them is empty if there is no such day.

    Attributes:
        day_first: The date if the day comes first, as ``2026-02-28`` or ``2026-02-28 14:30``.
        month_first: The date if the month comes first.
        has_points: Whether it is like ``3.4.2026``. Then the day is first, if nothing tells.
        can_be_a_version: Whether it is like ``3.4.26``, but not like ``03.04.26``.
    """

    day_first: str
    month_first: str
    has_points: bool = False
    can_be_a_version: bool = False

    @property
    def is_open(self) -> bool:
        """Whether it can be two different days."""
        return bool(self.day_first and self.month_first) and self.day_first != self.month_first

    def choose(self, order: Order) -> str:
        """Return the date by the order in its column, or the only one that there is."""
        first, other = self.day_first, self.month_first
        return (other or first) if order == MONTH_FIRST else (first or other)


@lru_cache(maxsize=20_000)
def read_date(cell: str) -> Reading | None:
    """Return the date in a cell, or None if it holds something else, or more than a date."""
    if len(cell) > _MOST_CHARS or not any(map(str.isdigit, cell)):
        return None
    if _SORTED.fullmatch(cell):
        year, month, day = map(int, cell[:10].split("-"))
        return Reading(cell, cell) if _write(year, month, day) else None
    found = next(filter(None, (form.fullmatch(cell) for form in _FORMS)), None)
    time = _read_time(found) if found else None
    reading = _read_day(found, time) if found and time is not None else None
    return reading if reading and any(reading[:2]) else None


def _read_day(found: re.Match[str], time: str) -> Reading:
    """Return both ways to read what is before the *time*, each empty if there is no such day."""
    parts = found.groupdict()
    year = int(parts["year"])
    has_whole_year = len(parts["year"]) > len("26")
    if not has_whole_year:
        year += 1900 if year >= _FIRST_OF_THE_1900S else 2000
    if month := parts.get("month"):
        day = _write(year, _MONTHS[month[:3].lower()], int(parts["one"]), time)
        return Reading(day, day)
    one, two = int(parts["one"]), int(parts["two"])
    day_first = _write(year, two, one, time)
    if "sign" not in parts:
        return Reading(day_first, day_first)
    has_points = parts["sign"] == "."
    is_padded = has_whole_year or "0" in (parts["one"][0], parts["two"][0])
    month_first = _write(year, one, two, time)
    return Reading(day_first, month_first, has_points, has_points and not is_padded)


def _read_time(found: re.Match[str]) -> str | None:
    """Return `` 14:30`` for the time behind a date, an empty text without one, or None."""
    if not found["hour"]:
        return ""
    hour = int(found["hour"])
    if found["half"]:
        if not 0 < hour <= _NOON:
            return None
        hour = hour % _NOON + (_NOON if found["half"] in "pP" else 0)
    second = f":{found['second']}" if found["second"] else ""
    return f" {hour:02d}:{found['minute']}{second}" if hour < 2 * _NOON else None


def _write(year: int, month: int, day: int, time: str = "") -> str:
    with suppress(ValueError):
        return f"{date(year, month, day).isoformat()}{time}"
    return ""


@dataclass(slots=True)
class DateFinder:
    """Finds out from the dates of a column whether the day or the month comes first.

    Attributes:
        example: The first date that isn't written like ``2026-02-28``.
        opened: The first one that can be two days.
        other: The first text that is no date, such as ``TBD``.
    """

    example: str = ""
    opened: str = ""
    other: str = ""
    _dates: int = 0
    _day_first: int = 0
    _month_first: int = 0
    _has_slashes: bool = False
    _versions: int = 0
    _others: set[str] = field(default_factory=set)

    def add(self, cell: str) -> None:
        """Count a cell."""
        reading = read_date(cell)
        if not reading:
            self.other = self.other or cell
            if len(self._others) <= _MOST_WORDS:
                self._others.add(cell)
            return
        self._dates += 1
        if reading.day_first != cell and reading.month_first != cell:
            self.example = self.example or cell
        self._day_first += not reading.month_first
        self._month_first += not reading.day_first
        if reading.is_open:
            self.opened = self.opened or cell
            self._has_slashes = self._has_slashes or not reading.has_points
        self._versions += reading.can_be_a_version

    @property
    def is_empty(self) -> bool:
        """Whether no date was found."""
        return not self._dates

    @property
    def order(self) -> Order | None:
        """What comes first, or None if no date tells."""
        if self._month_first:
            return MONTH_FIRST
        has_points_only = bool(self.opened) and not self._has_slashes
        return DAY_FIRST if self._day_first or has_points_only else None

    @property
    def is_open(self) -> bool:
        """Whether nothing tells what 03/04/2026 is."""
        return bool(self.opened) and self.order is None

    def are_dates(self, values: int, *, is_named_version: bool) -> bool:
        """Return whether a column is one of dates.

        Args:
            values: How many values it has, with those that are no dates.
            is_named_version: Whether its name speaks of versions, such as ``13.2.24``.
        """
        is_mixed = self._day_first and self._month_first
        is_unclear = is_named_version or not self._day_first
        is_version = self._versions == self._dates and is_unclear
        # TBD in most cells changes nothing, but as many different texts as dates do.
        has_few_words = len(self._others) <= min(self._dates - 1, _MOST_WORDS)
        has_dates = 0 < values <= 2 * self._dates or has_few_words
        return has_dates and not is_mixed and not is_version

    def advise(self, name: str) -> str:
        """Return how a question gets dates that SQLite can compare.

        Args:
            name: The column, as a question has to write it.
        """
        if self.is_open:
            return _describe_orders(name, self.opened)
        reading = read_date(self.example)
        shown = reading.choose(self.order or DAY_FIRST) if reading else ""
        return f"to_date({name}), which is '{shown}' for {self.example!r}"


def _describe_orders(name: str, cell: str) -> str:
    reading = read_date(cell)
    days = (reading.day_first, reading.month_first) if reading else ("", "")
    return (
        f"to_date({name}, '{DAY_FIRST}') if {cell!r} is {days[0]}, or "
        f"to_date({name}, '{MONTH_FIRST}') if it is {days[1]}"
    )


class DateReader:
    """Reads the dates in the files of one question.

    Attributes:
        unread: Texts in which ``to_date`` found no date.
        mistake: Why a date can't be read, and what to change, or empty.
    """

    def __init__(self) -> None:
        self.unread: set[str] = set()
        self.mistake = ""
        self._known: dict[str, str] = {}  # What can be two days, by its column, or empty.
        self._orders: set[Order | None] = set()

    def add_to(self, db: sqlite3.Connection) -> None:
        """Give a database the function ``to_date``."""
        db.create_function("to_date", 1, self.to_date)
        db.create_function("to_date", 2, self.to_date)

    def learn_order(self, order: Order | None) -> None:
        """Note what comes first in a column, for the dates in the question."""
        self._orders.add(order)

    def learn(self, cell: str, order: Order | None) -> None:
        """Note what a cell means, by what comes first in its column."""
        reading = read_date(cell)
        if reading and reading.is_open:
            day = reading.choose(order) if order else ""
            if self._known.setdefault(cell, day) != day:
                self._known[cell] = ""

    def find_date(self, text: str, order: Order | None = None) -> str:
        """Return the date in a text as ``2026-02-28``, or an empty text.

        Args:
            text: The text.
            order: What comes first where the files don't tell.
        """
        reading = read_date(text.strip())
        if not reading:
            return ""
        if not reading.is_open:
            return reading.choose(DAY_FIRST)
        if known := self._known.get(text.strip()):
            return known
        if order is None and text.strip() not in self._known:
            only = next(iter(self._orders)) if len(self._orders) == 1 else None
            order = only or (DAY_FIRST if reading.has_points else None)
        return reading.choose(order) if order else ""

    def to_date(self, value: Value, form: Value = None) -> Value:
        """Return a date as ``2026-02-28``, or None if there is none.

        Args:
            value: The date in any form.
            form: ``DMY`` or ``MDY``, or a form such as ``dd/mm/yyyy``.

        Raises:
            ValueError: If it can be two days, or if *form* isn't right.
        """
        if not isinstance(value, str) or not value.strip():
            return None
        text = value.strip()
        order = None if form is None else self._read_form(str(form))
        day = self.find_date(text) if order is None else self._read_as(text, order)
        if not day and read_date(text):
            self.mistake = f"{text!r} can be two days. Use {_describe_orders('...', text)}."
            raise ValueError(self.mistake)
        if not day:
            self.unread.add(text[:_MOST_CHARS])
        return day or None

    def _read_form(self, form: str) -> Order | None:
        """Return what comes first in a form, or None for ``yyyy-mm-dd``, which isn't open."""
        letters = re.sub(r"[^dmby]", "", form.lower())
        if not letters:
            self.mistake = _WRONG_FORM
            raise ValueError(self.mistake)
        return {"d": DAY_FIRST, "y": None}.get(letters[0], MONTH_FIRST)

    def _read_as(self, text: str, order: Order) -> str:
        reading = read_date(text)
        day = reading.choose(order) if reading else ""
        known = self._known.get(text)
        if known and known != day:
            self.mistake = (
                f"The other dates in the files show that {text!r} is {known}. Use to_date(...) "
                "without a second value."
            )
            raise ValueError(self.mistake)
        return day
