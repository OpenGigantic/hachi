"""Find columns of times that are written with a point, such as ``07.30`` below ``Beginn``.

As a number, ``7.30`` is 18 minutes after 7. A column of the times ``07.30`` and ``16.45``, or of
``7.30 Uhr``, gets a colon in the table, so SQLite reads them. Hours, prices, and seconds look like
``7.30``, so no rule can tell for certain. There, the table keeps the numbers of the file, and a
question that calculates with them has to say which of the two they are.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.tools._amounts import Value
    from hachi.tools._file_table import Column

_TIME = re.compile(
    r"(?P<hour>[01]?[0-9]|2[0-4])(?:(?P<sign>[.:])(?P<minute>[0-5][0-9]))?"
    r"(?:\s?(?:(?P<word>uhr|wib|wita|wit|[ap]\.?m\.?)|(?P<hours>hrs|hs|h)))?",
    re.IGNORECASE,
)
_HAS_A_DIGIT = re.compile(r"[0-9]")
_WORDS = re.compile(r"[^\W\d_]+")
_BEGINS_OR_ENDS = frozenset(
    "begin beginn begins start starts started anfang end ende ends ended finish stop stops "  # noqa: SIM905
    "schluss mulai selesai inicio fin inizio fine debut début alku loppu slut slutt uhrzeit "
    "pukul abfahrt ankunft departure arrival departs arrives salida llegada partenza arrivo "
    "départ arrivée".split()
)
_ONLY_TIMES = frozenset(
    "uhrzeit pukul abfahrt ankunft departure arrival departs arrives salida llegada partenza "  # noqa: SIM905
    "arrivo départ arrivée".split()
)
_HALVES_OF_A_SPAN = frozenset(
    "von bis from to until fra til dari sampai open opens close closes in out".split()  # noqa: SIM905
)
_CAN_BE_A_TIME = _HALVES_OF_A_SPAN | {"time", "zeit", "jam", "hora", "heure", "ora"}
_BESIDE_THEM = frozenset(
    "shift schicht work arbeit arbeits kerja train zug actual planned scheduled expected estimated "  # noqa: SIM905
    "ist soll plan geplant tatsächlich rencana jadwal real prevista effettivo prévu réel".split()
)
_CAN_BE_A_LENGTH = frozenset(("stop", "stops"))
_CAN_BE_A_TIME_HERE = (
    "number, or times such as '{example}'; as numbers, they have no zero at the end, and "
    "to_number({name}, 'h:mm') gives the hours"
)
_GIVES_ITS_HOURS = (
    "to_number({name}, 'h:mm'), which is {hours:.6g} hours for {cell!r} if this is a time of day"
)
_QUARTERS = frozenset((0, 15, 30, 45))
_ODD_QUARTERS = frozenset((15, 45))  # Half an hour is also 7.50, and 7.30 can be any number.
_MONTHS = 12
_MINUTES_OF_A_PLAN = 5  # Most plans count in such steps. The seconds of a race don't.
_MINUTES_OF_AN_HOUR = 60
_PARTS_OF_AN_HOUR = frozenset(("25", "5", "75"))  # Behind the point of a number.
_HALF_PAST = "3"
_LEAST_CELLS = 2
_LEAST_TIMES_OF_A_PLAN = 4
_LEAST_CELLS_OF_TWO = 6  # What two columns need if nothing but their minutes tells.
_LEAST_HOUR = 5  # A list of working hours has a later one. The parts of a short film don't.


@dataclass
class PointedClockFinder:
    """What the cells of a column have in common, if all of them can be times.

    Attributes:
        can_be: Whether each cell with a digit can be a time.
        cells: How many times have minutes.
        texts: How many cells have no digit, such as ``off``.
        has_word: Whether one is like ``7.30 Uhr``, which is no number.
        has_hours: Whether one is like ``7.30 h``, which can be 7.3 hours.
        signs: The signs before the minutes.
        minutes: All different minutes.
        latest: The latest hour.
        example: The first time that would be wrong as a number: with minutes, and without a word.
        with_word: The first time with a word.
        with_zero: The first one with a zero at the end that a number loses, such as ``7.30``.
        is_padded: Whether each hour has two digits.
        has_zero: Whether one begins with a zero.
    """

    can_be: bool = True
    cells: int = 0
    texts: int = 0
    has_word: bool = False
    has_hours: bool = False
    signs: set[str] = field(default_factory=set)
    minutes: set[int] = field(default_factory=set)
    latest: int = 0
    example: str = ""
    with_word: str = ""
    with_zero: str = ""
    is_padded: bool = True
    has_zero: bool = False

    def add(self, cell: str) -> None:
        if not self.can_be:
            return
        if not _HAS_A_DIGIT.search(cell):
            self.texts += 1
            return
        found = _TIME.fullmatch(cell)
        if not found:
            self.can_be = False
            return
        self.has_word |= bool(found["word"])
        self.with_word = self.with_word or (cell if found["word"] else "")
        self.has_hours |= bool(found["hours"])
        self.latest = max(self.latest, int(found["hour"]))
        if found["minute"]:
            self.cells += 1
            self.signs.add(found["sign"])
            is_number = found["sign"] == "." and not found["word"]
            if is_number and int(found["minute"]):
                self.example = self.example or cell
                self.with_zero = self.with_zero or (cell if cell.endswith("0") else "")
            self.minutes.add(int(found["minute"]))
            self.is_padded &= len(found["hour"]) > 1
            self.has_zero |= found["hour"].startswith("0") and len(found["hour"]) > 1

    def describe(self, name: str) -> str:
        """Return what a question has to know about a column of numbers that can be times.

        Args:
            name: The column, as a question has to write it.
        """
        return _CAN_BE_A_TIME_HERE.format(name=name, example=self.with_zero or self.example)

    def advise(self, name: str) -> str:
        """Return how a question gets the hours of times such as ``08.10``.

        Args:
            name: The column, as a question has to write it.
        """
        found = _TIME.fullmatch(self.example)
        if not found:
            return f"to_number({name}, 'h:mm')"
        hours = int(found["hour"]) + int(found["minute"]) / _MINUTES_OF_AN_HOUR
        return _GIVES_ITS_HOURS.format(name=name, hours=hours, cell=self.example)

    def fits(self, name: str, *, is_in_a_span: bool = False) -> bool:
        """Return whether the name and the cells allow that these are times of day.

        Args:
            name: The name of the column.
            is_in_a_span: Whether another column that can be the other half of a span, as in from
                and to, has times.
        """
        words = set(_WORDS.findall(name.lower()))
        if not (self.can_be and self.signs) or self.texts >= self.cells:
            return False
        if self.cells < _LEAST_CELLS or words - _BEGINS_OR_ENDS - _CAN_BE_A_TIME - _BESIDE_THEM:
            return False
        # From and to also have prices, but none is written like 08.10.
        is_sure = self.is_like_a_clock or self.minutes <= _QUARTERS
        is_other_half = is_in_a_span and words & _HALVES_OF_A_SPAN
        return bool(
            words & _BEGINS_OR_ENDS or (words & _CAN_BE_A_TIME and is_sure) or is_other_half
        )

    def has_both_signs(self, name: str) -> bool:
        """Return whether ``7.20`` is beside ``8:10`` below a name that can have times."""
        return len(self.signs) > 1 and self.can_be_beside_them(name)

    def can_be_beside_them(self, name: str) -> bool:
        """Return whether these are times, too, if another column has them for certain."""
        words = set(_WORDS.findall(name.lower()))
        if words - _BEGINS_OR_ENDS - _CAN_BE_A_TIME - _BESIDE_THEM or words & _CAN_BE_A_LENGTH:
            return False  # Such as a start price, or a stop of 0.50 hours.
        has_steps = all(minute % _MINUTES_OF_A_PLAN == 0 for minute in self.minutes)
        is_named = words & _BEGINS_OR_ENDS or (words & _CAN_BE_A_TIME and has_steps)
        return bool(self.can_be and self.texts < self.cells and is_named)

    @property
    def is_like_a_clock(self) -> bool:
        """Whether each hour has two digits, and one of them begins with a zero."""
        return self.is_padded and self.has_zero

    @property
    def is_certain(self) -> bool:
        """Whether a column that fits has times, whatever the other columns have."""
        has_quarters = self.has_hours and self.minutes <= _QUARTERS and self.latest >= _LEAST_HOUR
        return self.has_word or self.is_like_a_clock or len(self.signs) > 1 or has_quarters

    @property
    def is_a_plan(self) -> bool:
        """Whether the times are like ``08.10`` and ``16.35``, in steps of five minutes.

        Among two or three of them, seconds such as ``09.55`` can look the same by chance.
        """
        is_enough = self.cells >= _LEAST_TIMES_OF_A_PLAN or self.minutes <= _QUARTERS
        has_steps = all(each % _MINUTES_OF_A_PLAN == 0 for each in self.minutes)
        return self.is_like_a_clock and is_enough and has_steps

    @property
    def can_be_a_day(self) -> bool:
        """Whether all of them can also be days of a year, such as ``08.10`` and ``22.12``."""
        return not self.has_word and all(1 <= each <= _MONTHS for each in self.minutes)

    @property
    def has_only_quarters(self) -> bool:
        return self.minutes <= _QUARTERS and self.latest >= _LEAST_HOUR


def find_certain_clocks(names: Sequence[str], finders: Sequence[PointedClockFinder]) -> list[int]:
    """Return the places of the columns that can't be anything but times of day.

    Below ``Ende``, ``16.45`` is one if ``Beginn`` has ``08.15``. A price beside a column ``Time``
    isn't, because these two are no pair.

    Args:
        names: The names of the columns.
        finders: What looked at the cells of each one.
    """
    pointed = {place: finder for place, finder in enumerate(finders) if "." in finder.signs}
    certain = {place for place, finder in pointed.items() if finder.can_be and finder.has_word}
    if any(finder.has_both_signs(names[place]) for place, finder in pointed.items()):
        certain |= {
            place for place, finder in pointed.items() if finder.can_be_beside_them(names[place])
        }
    padded = {
        place: finder
        for place, finder in pointed.items()
        if finder.is_padded
        and finder.fits(names[place], is_in_a_span=True)
        and not finder.can_be_a_day
    }
    certain |= {
        place
        for place, finder in padded.items()
        if finder.is_a_plan or (finder.is_like_a_clock and _names(_ONLY_TIMES, names[place]))
    }
    for pair in (_BEGINS_OR_ENDS, _HALVES_OF_A_SPAN):
        both = {place for place in pointed if _names(pair, names[place])}
        halves = {place for place in both if place in padded}
        if both & certain or (len(halves) > 1 and any(padded[each].has_zero for each in halves)):
            certain |= halves
    return sorted(certain)


def write_with_colon(cell: str) -> str:
    """Return ``7.30 Uhr`` as ``7:30 Uhr``, and any other text as it is.

    Args:
        cell: A cell of a column that has times for certain.
    """
    found = _TIME.fullmatch(cell)
    if not found or found["sign"] != ".":
        return cell
    return f"{cell[: found.start('sign')]}:{cell[found.end('sign') :]}"


def find_times_in_numbers(column: Column, numbers: set[Value]) -> set[Value]:
    """Return the numbers of a column if they can be times, such as 7.3 for ``7.30``.

    Next to ``8.25``, a 7.5 is a number of hours, and stays one if a question reads it as a time.

    Args:
        column: The column.
        numbers: All different numbers in it.
    """
    plain = [number for number in numbers if isinstance(number, (int, float))]
    decimals = {f"{number:.10g}".partition(".")[2] for number in plain} - {""}
    if any(int(f"{each:0<2}") >= _MINUTES_OF_AN_HOUR for each in decimals):
        return set()
    cut = {each for each in decimals if len(each) == 1}  # 7.3 in a workbook can be 7.30.
    has_odd_ones = bool(decimals - cut - _PARTS_OF_AN_HOUR)
    is_like_the_file = column.clocks.can_be or cut <= {_HALF_PAST}
    has_others = is_like_the_file and bool(decimals - _PARTS_OF_AN_HOUR)
    return numbers if column.has_pointed_clocks or has_odd_ones or has_others else set()


def find_pointed_clocks(names: Sequence[str], finders: Sequence[PointedClockFinder]) -> list[int]:
    """Return the places of the columns that have times with a point.

    If one column has them for certain, the others that fit do so, too. Otherwise, two columns
    such as ``Beginn`` and ``Ende`` need enough times that are all at a quarter of an hour,
    and not only at a half or a full one.

    Args:
        names: The names of the columns.
        finders: What looked at the cells of each one.
    """
    is_in_a_span = any(
        finder.is_like_a_clock and finder.fits(name) and _names(_HALVES_OF_A_SPAN, name)
        for name, finder in zip(names, finders, strict=True)
    )
    pairs = enumerate(zip(names, finders, strict=True))
    found = {
        place: finder
        for place, (name, finder) in pairs
        if finder.fits(name, is_in_a_span=is_in_a_span)
    }
    if not any(
        each.is_certain or _names(_ONLY_TIMES, names[place]) for place, each in found.items()
    ):
        found = {place: each for place, each in found.items() if each.has_only_quarters}
        is_enough = sum(each.cells for each in found.values()) >= _LEAST_CELLS_OF_TWO
        has_odd_ones = any(each.minutes & _ODD_QUARTERS for each in found.values())
        found = found if is_enough and has_odd_ones and len(found) > 1 else {}
    return [place for place, finder in found.items() if finder.example]


def _names(words: frozenset[str], name: str) -> bool:
    return not words.isdisjoint(_WORDS.findall(name.lower()))
