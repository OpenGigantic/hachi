"""Find out from the cells of a column how it writes its amounts, and what their units mean."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.tools._amounts import find_unit_of, has_comma, read_both_ways
from hachi.tools._parts_of_amounts import describe_clock, is_ratio, read_whole
from hachi.tools._units import HOUR, METER, MINUTE, MONTH, are_of_one_kind

if TYPE_CHECKING:
    from collections.abc import Collection

    from hachi.tools._amounts import Sign
    from hachi.tools._mixed_times import UnlikeNumber
    from hachi.tools._units import Unit

_CODE = re.compile(r"\+?0[0-9]|[0-9]+-$|.*\+$")  # A phone number, 2- as a grade, and 18+.
_ROOM = re.compile(r"R[0-9]{1,3}")  # Or a route or a result, but R1200 is an amount in rand.
_TWO_DECIMALS = re.compile(r"[.,][0-9]{1,2}$")
# One letter can be a building or a class, as in 12 B.
_BEFORE_A_WORD = re.compile(r"[-\u2212]?[0-9][0-9.,'\u2019\s]*(?P<word>[^\W\d_]{2,}\.?)")
_MOST_WORDS = 10
_LEAST_WORDS = 3
_MOST_KEPT = 100_000
_MOSTLY_PLAIN = 0.7  # Beside 312 and 184, "96 s." and "150 str." are numbers of pages, too.


@dataclass(slots=True)
class AmountFinder:
    """Finds out from the amounts of a column how it writes them.

    Attributes:
        others: How many texts are no amount that can be read.
        odd: How many of them have a digit.
        strange: The words of those that have one behind a number, such as ``bol.``.
        other: The first one of them.
        odd_one: The first one with a digit.
        has_ratios: Whether one of them is a ratio or a score, such as ``16:9``.
        open_clock: The first time that can be hours or minutes, such as ``59:12``.
        has_full_clocks: Whether it has others, such as ``1:02:45`` and ``9:30 AM``.
        unlike: A number that has another unit than the times, such as 45 beside ``0:45``.
        has_decimal_hours: Whether there are numbers such as 7.5 and 7.75 beside the times, so that
            7.25 isn't 25 minutes past seven.
        only_point: How many can only be read with a point before the decimals.
        only_comma: How many can only be read with a comma there.
        with_comma: How many are like ``1,200``, which could be 1200 or 1.2.
        with_point: How many are like ``1.200``.
        units: What is beside the numbers, such as ``€``, and how often.
        shortened: Each one with decimals but no unit, by its text without a zero at the end.
        has_codes: Whether some are a name, such as ``0170 12345`` and ``18+``, or a list. ``1,2``
            and ``1,20`` are different lists, but the same amount.
        example: The first one that can be read in two ways.
        rooms: How many are like ``R12``, which can be a name.
        below_zero: The first one that is below zero without a minus before it, such as ``(300)``.
        smallest_share: The one of those with ``%`` that is nearest to 0, but not 0.
    """

    others: int = 0
    odd: int = 0
    strange: Counter[str] = field(default_factory=Counter)
    other: str = ""
    odd_one: str = ""
    has_ratios: bool = False
    open_clock: str = ""
    has_full_clocks: bool = False
    unlike: UnlikeNumber | None = None
    has_decimal_hours: bool = False
    only_point: int = 0
    only_comma: int = 0
    with_comma: int = 0
    with_point: int = 0
    units: Counter[Unit | None] = field(default_factory=Counter)
    shortened: dict[str, str] = field(default_factory=dict)
    has_codes: bool = False
    example: str = ""
    rooms: int = 0
    below_zero: str = ""
    smallest_share: str = ""
    _smallest: float = math.inf

    def add(self, cell: str) -> None:
        """Count a text that isn't a plain number."""
        as_point, as_comma = read_both_ways(cell)
        if as_point is None and as_comma is None:
            self._add_other(cell)
            return
        if (whole := read_whole(cell)) and not whole.unit:
            self.has_full_clocks = self.has_full_clocks or not whole.is_open
            self.open_clock = self.open_clock or (cell if whole.is_open else "")
        unit = find_unit_of(cell)
        self.units[unit] += 1
        self.rooms += bool(_ROOM.fullmatch(cell))
        self.has_codes = self.has_codes or (":" not in cell and bool(_CODE.match(cell)))
        if unit is None and len(self.shortened) < _MOST_KEPT and _TWO_DECIMALS.search(cell):
            self.has_codes |= self.shortened.setdefault(cell.removesuffix("0"), cell) != cell
        value = as_comma if as_point is None else as_point
        if not self.below_zero and value is not None and value < 0 and cell[0] not in "-\u2212":
            self.below_zero = cell
        if unit and unit.name == "%" and value and abs(value) < self._smallest:
            self._smallest, self.smallest_share = abs(value), cell
        if as_comma is None:
            self.only_point += 1
        elif as_point is None:
            self.only_comma += 1
        elif as_point != as_comma:
            self.example = self.example or cell
            self.with_comma += has_comma(as_point, as_comma)
            self.with_point += not has_comma(as_point, as_comma)

    def _add_other(self, cell: str) -> None:
        self.others += 1
        self.other = self.other or cell
        self.has_ratios = self.has_ratios or is_ratio(cell)
        if any(map(str.isdigit, cell)):
            self.odd += 1
            self.odd_one = self.odd_one or cell
        if (found := _BEFORE_A_WORD.fullmatch(cell)) and len(self.strange) < _MOST_WORDS:
            self.strange[found["word"].lower()] += 1

    def is_readable(self) -> bool:
        """Return whether all texts are amounts that can be compared with each other."""
        is_clear = not (self.only_point and self.only_comma)
        # Beside 2 kg and 500 g, nobody knows what 3 is, and beside 10%, 10 isn't the same.
        has_shares = any(unit.name == "%" for unit in self.known_units)
        is_known = not self.units[None] or (len(self.known_units) < 2 and not has_shares)
        can_compare = are_of_one_kind(self.known_units) and is_known
        is_clear = is_clear and not self.has_unclear_times
        return not self.others and not self.has_codes and can_compare and is_clear

    @property
    def own_words(self) -> tuple[str, ...]:
        """The word that is behind the number in each odd text, if there is nothing else.

        It is a unit that nobody has listed. There can be a second form, such as its plural.
        """
        if self.odd < _LEAST_WORDS or self.odd != self.strange.total() or self.known_units:
            return ()
        first, *more = sorted(self.strange, key=len)
        is_one = not more or (len(more) == 1 and more[0].startswith(first))
        return (*more, first) if is_one else ()

    @property
    def mixes_clocks(self) -> bool:
        """Whether it has ``1:02:45`` and ``59:12``, which is mostly less than an hour there."""
        return bool(self.open_clock) and self.has_full_clocks

    @property
    def has_times(self) -> bool:
        """Whether amounts count in hours, such as ``0:45``, ``1:02:45``, and ``8 h``."""
        has_clocks = bool(self.open_clock) or self.has_full_clocks
        return has_clocks or self.known_units == [HOUR]

    @property
    def has_other_times(self) -> bool:
        """Whether it has amounts such as ``45 min`` and ``2 d``, and not only hours."""
        return any(unit.kind == HOUR.kind and unit != HOUR for unit in self.known_units)

    @property
    def has_unclear_times(self) -> bool:
        """Whether its times can't be used as numbers before a question says what they are."""
        is_mixed = self.has_full_clocks or self.has_other_times
        return bool(self.unlike) or (bool(self.open_clock) and is_mixed)

    def describe_times(self, name: str) -> str:
        """Return how a question gets numbers from its times.

        Args:
            name: The column, as a question has to write it.
        """
        return self.unlike.describe(name) if self.unlike else describe_clock(name, self.open_clock)

    @property
    def has_plain(self) -> bool:
        """Whether it has numbers without a unit beside others with one."""
        return self.units[None] > 0 and bool(self.known_units)

    @property
    def only_unit(self) -> Unit | None:
        """The unit of all amounts that have one."""
        units = self.known_units
        return units[0] if len(units) == 1 else None

    @property
    def known_units(self) -> list[Unit]:
        """The units, those first that most amounts have."""
        written = [unit for unit, _ in self.units.most_common() if unit]
        meant = self.find_meanings(written)
        if self.has_full_clocks and any(unit.kind == HOUR.kind for unit in written):
            written.append(HOUR)  # Of 1:02:45, beside 45 min.
        return list(dict.fromkeys(unit for each in written if (unit := meant.get(each, each))))

    def find_meanings(self, written: Collection[Unit]) -> dict[Unit, Unit | None]:
        """Return the units that mean something else beside the others, or nothing.

        An m is a minute beside ``30 min``, and a month beside ``1 year``. Where most cells are
        plain numbers, and the units have nothing to do with each other, they are only remarks.

        Args:
            written: The units as they are written.
        """
        if are_of_one_kind(written):
            return {}
        others = {unit.kind for unit in written if unit != METER and unit.name != "ms"}
        for unit in (MINUTE, MONTH):
            if METER in written and others == {unit.kind}:
                return {METER: unit}
        is_stray = self.units[None] > sum(self.units.values()) * _MOSTLY_PLAIN
        return dict.fromkeys(written) if is_stray else {}

    @property
    def is_named_only(self) -> bool:
        """Whether its amounts are names, such as the room 12 B, or a ratio, such as 21:15."""
        # Beside 3 MB, a B is a byte.
        are_rooms = 0 < self.rooms == sum(self.units.values()) - self.units[None]
        return self.has_ratios or are_rooms or [each.name for each in self.known_units] == ["B"]

    @property
    def mixes_measures(self) -> bool:
        """Whether its units have nothing to do with each other, such as those of 3 m and 20 ms."""
        return not are_of_one_kind(self.known_units) and not all(
            unit.is_money for unit in self.known_units
        )

    def find_decimal(self, usual: Sign | None) -> Sign | None:
        """Return the sign before the decimals, or None if the amounts don't tell.

        Args:
            usual: The one that such a file mostly has, or None if that isn't known.
        """
        if self.only_point or self.only_comma:
            both = self.only_point and self.only_comma
            return None if both else "." if self.only_point else ","
        if self.with_comma and not self.with_point and usual == ".":
            return "."
        return "," if self.with_point and not self.with_comma and usual == "," else None

    @property
    def is_unclear(self) -> bool:
        """Whether it has amounts like ``1.200``, and none that tells what they are."""
        return bool(self.with_comma or self.with_point) and not (self.only_point or self.only_comma)
