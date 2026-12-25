"""Find columns of times that are written with a point, such as ``07.30`` below ``Beginn``.

As a number, ``7.30`` is 18 minutes after 7. Hours, prices, and seconds look the same, so no rule
can tell for certain. The table keeps the numbers of the file, and a question that calculates with
them has to say which of the two they are.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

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
_CAN_BE_A_TIME = frozenset(
    "von bis from to until fra til dari sampai time zeit jam hora heure ora open opens close "  # noqa: SIM905
    "closes in out".split()
)
_BESIDE_THEM = frozenset(
    "shift schicht work arbeit arbeits kerja train zug actual planned scheduled expected estimated "  # noqa: SIM905
    "ist soll plan geplant tatsächlich rencana jadwal real prevista effettivo prévu réel".split()
)
_QUARTERS = frozenset((0, 15, 30, 45))
_ODD_QUARTERS = frozenset((15, 45))  # Half an hour is also 7.50, and 7.30 can be any number.
_LEAST_CELLS = 2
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
            if not self.example and is_number and int(found["minute"]):
                self.example = cell
            self.minutes.add(int(found["minute"]))
            self.is_padded &= len(found["hour"]) > 1
            self.has_zero |= found["hour"].startswith("0") and len(found["hour"]) > 1

    def fits(self, name: str) -> bool:
        """Return whether the name and the cells allow that these are times of day."""
        words = set(_WORDS.findall(name.lower()))
        if not (self.can_be and self.signs) or self.texts >= self.cells:
            return False
        if self.cells < _LEAST_CELLS or words - _BEGINS_OR_ENDS - _CAN_BE_A_TIME - _BESIDE_THEM:
            return False
        can_be = words & _CAN_BE_A_TIME and self.minutes <= _QUARTERS  # From and to have prices.
        return bool(words & _BEGINS_OR_ENDS or can_be)

    @property
    def is_certain(self) -> bool:
        """Whether a column that fits has times, whatever the other columns have."""
        is_like_a_clock = self.is_padded and self.has_zero
        has_quarters = self.has_hours and self.minutes <= _QUARTERS and self.latest >= _LEAST_HOUR
        return self.has_word or is_like_a_clock or len(self.signs) > 1 or has_quarters

    @property
    def has_only_quarters(self) -> bool:
        return self.minutes <= _QUARTERS and self.latest >= _LEAST_HOUR


def find_pointed_clocks(names: Sequence[str], finders: Sequence[PointedClockFinder]) -> list[int]:
    """Return the places of the columns that have times with a point.

    If one column has them for certain, the others that fit do so, too. Otherwise, two columns
    such as ``Beginn`` and ``Ende`` need enough times that are all at a quarter of an hour,
    and not only at a half or a full one.

    Args:
        names: The names of the columns.
        finders: What looked at the cells of each one.
    """
    pairs = enumerate(zip(names, finders, strict=True))
    found = {place: finder for place, (name, finder) in pairs if finder.fits(name)}
    if not any(each.is_certain or _names_a_time(names[place]) for place, each in found.items()):
        found = {place: each for place, each in found.items() if each.has_only_quarters}
        is_enough = sum(each.cells for each in found.values()) >= _LEAST_CELLS_OF_TWO
        has_odd_ones = any(each.minutes & _ODD_QUARTERS for each in found.values())
        found = found if is_enough and has_odd_ones and len(found) > 1 else {}
    return [place for place, finder in found.items() if finder.example]


def _names_a_time(name: str) -> bool:
    return not _ONLY_TIMES.isdisjoint(_WORDS.findall(name.lower()))
