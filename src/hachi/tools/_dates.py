"""Read the dates in files, and write them as SQLite can sort and compare them: ``2026-02-28``."""

from __future__ import annotations

import re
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
_WRONG_FORM = (
    "The second value of to_date says which comes first: 'DMY' for the day, or 'MDY' for the "
    "month. Without it, to_date(date) is mostly enough."
)


@dataclass(slots=True)
class DateFinder:
    """Finds out from the dates of a column whether the day or the month comes first.

    Attributes:
        example: The first date that isn't written like ``2026-02-28``.
        opened: The first one that can be two days.
        other: The first text that is no date, such as ``TBD``.
        offsets: How far the times are from UTC, such as ``+05:30``.
    """

    example: str = ""
    opened: str = ""
    other: str = ""
    offsets: set[str] = field(default_factory=set)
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
        if reading.offset:
            self.offsets.add(reading.offset)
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
    def has_words(self) -> bool:
        """Whether there are texts without digits among the dates, such as ``TBD``."""
        return not all(any(map(str.isdigit, other)) for other in self._others)

    @property
    def order(self) -> Order | None:
        """What comes first, or None if no date tells.

        One date that is written in another way than all others is a mistake and tells nothing.
        """
        if not self._day_first and not self._month_first:
            return DAY_FIRST if self.opened and not self._has_slashes else None
        if self._day_first >= _CLEARLY_MORE * self._month_first:
            return DAY_FIRST
        return MONTH_FIRST if self._month_first >= _CLEARLY_MORE * self._day_first else None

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
        is_unclear = is_named_version or not self._day_first or bool(self._month_first)
        is_version = self._versions == self._dates and is_unclear
        # In 14/27/2019 and 27/14/2019 beside 27/27/2019, nothing is a date.
        has_both = bool(self._day_first and self._month_first)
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
        shown = reading.choose(self.order or DAY_FIRST) if reading else ""
        if reading and len(self.offsets) > 1:
            shown += reading.offset
        return f"to_date({name}), which is '{shown}' for {self.example!r}"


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
            return reading.choose(DAY_FIRST) + self._show_offset(reading)
        if known := self._known.get(text.strip()):
            return known + self._show_offset(reading)
        if order is None and text.strip() not in self._known:
            only = next(iter(self._orders)) if len(self._orders) == 1 else None
            order = only or (DAY_FIRST if reading.has_points else None)
        return reading.choose(order) + self._show_offset(reading) if order else ""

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
        if known and known != day:
            self.mistake = (
                f"The other dates in the files show that {text!r} is {known}. Use to_date(...) "
                "without a second value."
            )
            raise ValueError(self.mistake)
        return day + self._show_offset(reading) if reading else ""
