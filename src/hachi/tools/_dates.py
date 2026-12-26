"""Read the dates in files, and write them as SQLite can sort and compare them: ``2026-02-28``."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.tools._date_forms import DAY_FIRST, MONTH_FIRST, MOST_CHARS, read_date

if TYPE_CHECKING:
    import sqlite3

    from hachi.tools._amounts import Value
    from hachi.tools._date_forms import Order, Reading

_WHOLE_NUMBER = re.compile(r"((?:19|20)[0-9]{2})([01][0-9])([0-3][0-9])")  # 20260228
_MOST_WORDS = 20  # Different ones among the dates of a column, such as TBD, open, and n/a.
_CLEARLY_MORE = 10
_POINT = "."
_WRONG_FORM = (
    "The second value of to_date says which comes first: 'DMY' for the day, or 'MDY' for the "
    "month. Without it, to_date(date) is mostly enough."
)


@dataclass(slots=True)
class DateFinder:
    """Finds out from the dates of a column whether the day or the month comes first.

    The dates with each sign can have an order of their own, as 03/14/2026 and 14.03.2026 do.

    Attributes:
        example: The first date that isn't written like ``2026-02-28``.
        other: The first text that is no date, such as ``TBD``.
        offsets: How far the times are from UTC, such as ``+05:30``.
    """

    example: str = ""
    other: str = ""
    offsets: set[str] = field(default_factory=set)
    _dates: int = 0
    _day_first: Counter[str] = field(default_factory=Counter)  # By the sign, as the next two.
    _month_first: Counter[str] = field(default_factory=Counter)
    _open: dict[str, str] = field(default_factory=dict)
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
        if reading.offset:
            self.offsets.add(reading.offset)
        if reading.day_first != cell and reading.month_first != cell:
            self.example = self.example or cell
        self._day_first[reading.sign] += not reading.month_first
        self._month_first[reading.sign] += not reading.day_first
        if reading.is_open:
            self._open.setdefault(reading.sign, cell)
        self._versions += reading.can_be_a_version

    @property
    def is_empty(self) -> bool:
        """Whether no date was found."""
        return not self._dates

    @property
    def has_words(self) -> bool:
        """Whether there are texts without digits among the dates, such as ``TBD``."""
        return not all(any(map(str.isdigit, other)) for other in self._others)

    def find_order(self, sign: str) -> Order | None:
        """Return what comes first in the dates with a sign, or None if no date tells.

        Those with the same sign tell, or else the others. But 3.4.2026 is in April for most
        people, also beside 03/14/2026, so that stays open. Without any date that tells, it is.
        """
        if self._day_first[sign] or self._month_first[sign]:
            return _choose_order(self._day_first[sign], self._month_first[sign])
        order = _choose_order(self._day_first.total(), self._month_first.total())
        if sign != _POINT:
            return order
        tells_nothing = not self.tells_an_order and self._open.keys() <= {_POINT}
        return DAY_FIRST if order == DAY_FIRST or tells_nothing else None

    @property
    def tells_an_order(self) -> bool:
        """Whether a date such as 14.03.2026 can only be read in one way."""
        return bool(self._day_first.total() or self._month_first.total())

    @property
    def has_open_dates(self) -> bool:
        """Whether there are dates that could be two days without the others."""
        return bool(self._open)

    @property
    def opened(self) -> str:
        """The first date that can be two days, although there are others, or empty."""
        return next((day for sign, day in self._open.items() if not self.find_order(sign)), "")

    @property
    def is_open(self) -> bool:
        """Whether nothing tells what a date such as 03/04/2026 is."""
        return bool(self.opened)

    def are_dates(self, values: int, *, is_named_version: bool) -> bool:
        """Return whether a column is one of dates.

        Args:
            values: How many values it has, with those that are no dates.
            is_named_version: Whether its name speaks of versions, such as ``13.2.24``.
        """
        day_first, month_first = self._day_first.total(), self._month_first.total()
        is_unclear = is_named_version or not day_first or bool(month_first)
        is_version = self._versions == self._dates and is_unclear
        # In 14/27/2019 and 27/14/2019 beside 27/27/2019, nothing is a date.
        has_both = bool(day_first and month_first)
        is_code = has_both and any(any(map(str.isdigit, other)) for other in self._others)
        # TBD in most cells changes nothing, but as many different texts as dates do.
        has_few_words = len(self._others) <= min(self._dates - 1, _MOST_WORDS)
        has_dates = 0 < values <= 2 * self._dates or has_few_words
        return has_dates and not is_version and not is_code

    def advise(self, name: str) -> str:
        """Return how a question gets dates that SQLite can compare.

        Args:
            name: The column, as a question has to write it.
        """
        if self.is_open:
            return _describe_orders(name, self.opened)
        reading = read_date(self.example)
        shown = reading.choose(self.find_order(reading.sign) or DAY_FIRST) if reading else ""
        if reading and len(self.offsets) > 1:
            shown += reading.offset
        return f"to_date({name}), which is '{shown}' for {self.example!r}"


def _choose_order(day_first: int, month_first: int) -> Order | None:
    """Return the order that nearly all dates have. Another one among many is a mistake."""
    if day_first and day_first >= _CLEARLY_MORE * month_first:
        return DAY_FIRST
    return MONTH_FIRST if month_first and month_first >= _CLEARLY_MORE * day_first else None


def _describe_orders(name: str, cell: str) -> str:
    reading = read_date(cell)
    days = (reading.day_first, reading.month_first) if reading else ("", "")
    return (
        f"to_date({name}, '{DAY_FIRST}') if {cell!r} is {days[0]}, or "
        f"to_date({name}, '{MONTH_FIRST}') if it is {days[1]}"
    )


def write_out_date(text: str) -> str:
    """Return ``20260228`` as ``2026-02-28``, and any other text as it is."""
    found = _WHOLE_NUMBER.fullmatch(text)
    return "-".join(found.groups()) if found else text


class DateReader:
    """Reads the dates in the files of one question.

    Attributes:
        unread: Texts in which ``to_date`` found no date.
        mistake: Why a date can't be read, and what to change, or empty.
        offsets: How far the times in the files are from UTC. If that is the same for all, the
            dates are written without it, so that a day is the one in the file.
    """

    def __init__(self) -> None:
        self.unread: set[str] = set()
        self.mistake = ""
        self.offsets: set[str] = set()
        self._known: dict[str, str] = {}  # What can be two days, by its column, or empty.
        self._has_unclear = False
        self._finders: list[DateFinder] = []

    def add_to(self, db: sqlite3.Connection) -> None:
        """Give a database the function ``to_date``."""
        db.create_function("to_date", 1, self.to_date)
        db.create_function("to_date", 2, self.to_date)

    def learn_orders(self, finder: DateFinder) -> None:
        """Note what comes first in the dates of a column, for those in the question."""
        if finder.tells_an_order or finder.has_open_dates:
            self._finders.append(finder)

    def learn(self, cell: str, finder: DateFinder) -> None:
        """Note what a cell means, by what comes first in its column."""
        reading = read_date(cell)
        if reading and reading.is_open:
            order = finder.find_order(reading.sign)
            day = reading.choose(order) if order else ""
            if self._known.setdefault(cell, day) != day:
                day = self._known[cell] = ""
            self._has_unclear = self._has_unclear or not day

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
            return reading.choose(DAY_FIRST) + self._show_offset(reading)
        if known := self._known.get(text.strip()):
            return known + self._show_offset(reading)
        if order is None and text.strip() not in self._known:
            order = self._find_order(reading.sign)
        return reading.choose(order) + self._show_offset(reading) if order else ""

    def _find_order(self, sign: str) -> Order | None:
        """Return what comes first in a date of the question that no file has."""
        orders = {finder.find_order(sign) for finder in self._finders}
        only = [order for order in orders if order]
        if len(only) == 1:
            return only[0]
        return DAY_FIRST if sign == _POINT and not orders else None

    def describe_offsets(self) -> str:
        """Return a sentence about times that are in different zones, or an empty text."""
        if len(self.offsets) <= 1:
            return ""
        return (
            f" The times are in different zones ({', '.join(sorted(self.offsets))}). to_date keeps "
            "them, so sort by julianday(to_date(...)). date() and strftime() give the time in UTC."
        )

    def _show_offset(self, reading: Reading) -> str:
        return reading.offset if len(self.offsets) > 1 else ""

    def to_date(self, value: Value, form: Value = None) -> Value:
        """Return a date as ``2026-02-28``, or None if there is none.

        Args:
            value: The date in any form.
            form: ``DMY`` or ``MDY``, or a form such as ``dd/mm/yyyy``.

        Raises:
            ValueError: If it can be two days, or if *form* isn't right.
        """
        text = str(value or "").strip()
        if not text:
            return None
        text = write_out_date(text)
        order = None if form is None else self._read_form(str(form))
        day = self.find_date(text) if order is None else self._read_as(text, order)
        if not day and read_date(text):
            self.mistake = f"{text!r} can be two days. Use {_describe_orders('...', text)}."
            raise ValueError(self.mistake)
        if not day:
            self.unread.add(text[:MOST_CHARS])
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
        if known and known != day and self._has_unclear:
            day = known  # The order is meant for the other ones.
        elif known and known != day:
            self.mistake = (
                f"The other dates in the files show that {text!r} is {known}. Use to_date(...) "
                "without a second value."
            )
            raise ValueError(self.mistake)
        return day + self._show_offset(reading) if reading else ""
