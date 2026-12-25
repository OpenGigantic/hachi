"""Read amounts that are written for people, such as ``1,200.50 €``, ``1.200,50``, and ``(300)``.

``1,200`` is 1200 in one country and 1.2 in another. The other amounts of the same column mostly
tell which one it is. Where they don't, nothing here guesses.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

from hachi.tools._parts_of_amounts import (
    HOURS_FIRST,
    MINUTES_FIRST,
    convert_clock,
    describe_clock,
    is_ratio,
    read_whole,
)
from hachi.tools._short_numbers import write_cents, write_out
from hachi.tools._units import (
    METER,
    MINUTE,
    MONTH,
    Unit,
    are_of_one_kind,
    describe_mix,
    find_currency,
    find_unit,
)

if TYPE_CHECKING:
    from collections.abc import Collection

    Value = str | bytes | int | float | None

Sign = Literal[".", ","]

DATE = re.compile(r"[0-9][-/:][0-9]|[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2,4}")
NUMBER = re.compile(
    r"-?(?:(?:0|[1-9][0-9]{0,17})(?:\.[0-9]+)?|\.[0-9]{1,17})(?:[eE][+-]?[0-9]{1,2})?"
)
_SIDES = frozenset({"CR", "DR"})  # They say whether the amount was received or paid.
# People also write the apostrophe of 1'200 as U+2019, and a minus as U+2212.
_AMOUNT_SIGNS = re.compile(r"[0-9.,'\u2019%+()\-\u2212\s]")
_MEASURED = re.compile(  # 21st is a place.
    r"(?![0-9]*1st$)[-+\u2212]?\s?[0-9][0-9.,'\u2019\s]*(?P<unit>[^0-9\s.,()'\u2019+-][^0-9\s()]*)"
)
_PARTS = re.compile(r"(?P<before>[^0-9]*)(?P<number>[0-9][0-9.,'\u2019\s]*)(?P<after>[^0-9]*)")
_IN_BRACKETS = re.compile(r"([^0-9()]*)\(([^()]*[0-9][^()]*)\)([^0-9()]*)")  # $ (300.00)
_TWO_DECIMALS = re.compile(r"[.,][0-9]{1,2}$")
_MOST_DIGITS = 15  # Of more, a number loses the last ones, so two ids would be the same.
_CODE = re.compile(r"\+?0[0-9]|[0-9]+-$|.*\+$")  # A phone number, 2- as a grade, and 18+.
_ROOM = re.compile(r"R[0-9]{1,3}")  # Or a route or a result, but R1200 is an amount in rand.
_THREE_DIGITS = re.compile(r"[.,][0-9]{3}(?![0-9])")
_NO_VALUE = frozenset({"", "-", "n/a", "na", "nan", "none", "null"})
_WRONG_SIGN = (
    "The second value of to_number is the sign before the decimals, '.' or ',', or a unit "
    "such as 'kg'. Without it, to_number(price) is mostly enough."
)
_DIGITS_KEPT = 6  # Behind the point. 1.1 * 1000 is 1100.0000000000002.
_MOST_KEPT = 100_000
_MOST_CHARS_SHOWN = 30
_MOSTLY_PLAIN = 0.7  # Beside 312 and 184, "96 s." and "150 str." are numbers of pages, too.


def is_missing(cell: str) -> bool:
    """Return whether a cell says that there is no value."""
    return cell.lower() in _NO_VALUE


def is_amount(cell: str) -> bool:
    """Return whether the cell is an amount in a form for people, such as ``1.200,50 €``."""
    if read_whole(cell.strip()):
        return True
    if not 0 < sum(map(str.isdigit, cell)) <= _MOST_DIGITS or DATE.search(cell):
        return False
    cell = write_cents(cell)
    rest = _AMOUNT_SIGNS.sub("", cell)
    if not rest or rest.upper() in _SIDES or find_currency(rest):
        return True
    if find_currency(rest.partition("/")[0]) and find_unit(rest):  # € 45/h
        return True
    measured = _MEASURED.fullmatch(cell.strip())  # Of the others, none is before the number.
    return bool(measured and find_unit(measured["unit"]))


def find_unit_of(amount: str) -> Unit | None:
    """Return the unit of an amount, or None if it has none that is known."""
    whole = read_whole(amount.strip())
    return whole.unit if whole else find_unit(read_unit(amount).strip("-+\u2212/"))


def read_unit(amount: str) -> str:
    """Return what is beside the number in an amount, such as ``%`` and ``€``."""
    return re.sub(r"^[-+\u2212]|[0-9.,'\u2019()\s]", "", write_out(amount))


def has_more(amount: str) -> bool:
    """Return whether there is more in an amount than its number, such as a unit or brackets."""
    return not read_whole(amount.strip()) and ("(" in amount or bool(read_unit(amount)))


def read_amount(cell: str, decimal: Sign) -> float | None:
    """Return the number in an amount, or None if it isn't one that is written with *decimal*.

    An amount in brackets, with a minus on either side, or with ``DR`` is below zero. ``1.10.`` is
    none, because it is mostly a day or a chapter (BB-878).

    Args:
        cell: The amount.
        decimal: The sign before the decimals. The other one, a space, and an apostrophe divide
            the thousands.
    """
    if whole := read_whole(cell.strip()):
        return whole.number
    parts = _split(cell)
    value = _read_digits(parts[0], decimal) if parts else None
    return -value if value is not None and parts and parts[1] else value


def _split(cell: str) -> tuple[str, bool] | None:
    """Return the digits of an amount with the signs between them, and whether it is below zero."""
    text = write_cents(cell.strip())
    in_brackets = _IN_BRACKETS.fullmatch(text)
    found = _PARTS.fullmatch("".join(in_brackets.groups()) if in_brackets else text)
    if not found or not is_amount(text) or found["before"].strip() in (".", ","):
        return None
    number = found["number"].rstrip(" '\u2019\u00a0\u202f")
    beside = found["before"] + found["after"]
    minuses = beside.count("-") + beside.count("\u2212")
    if in_brackets and text[0] not in "-\u2212":  # For people, -(300) is the same as (300).
        minuses += 1
    if number[-1] in ".," or minuses > 1:
        return None
    unit = read_unit(text).upper()  # IDR is the rupiah, and no debit.
    return number, bool(minuses) or (unit.endswith("DR") and not find_currency(unit))


def _read_digits(number: str, decimal: Sign) -> float | None:
    whole, _, decimals = number.partition(decimal)
    groups = re.split(r"[.,'\u2019\s]", whole)
    if len(groups) > 1:
        # Three digits each, or two in India, but always three at the end.
        is_right = 0 < len(groups[0]) <= 3 and groups[0][0] != "0" and len(groups[-1]) == 3
        if not is_right or any(len(group) not in (2, 3) for group in groups[1:-1]):
            return None
    if not all(part.isdecimal() for part in (*groups, decimals or "0")):
        return None
    return float(f"{''.join(groups)}.{decimals or 0}")


def _read_both_ways(cell: str) -> tuple[float | None, float | None]:
    if whole := read_whole(cell.strip()):
        return whole.number, whole.number
    if not (parts := _split(cell)):
        return None, None
    as_point, as_comma = _read_digits(parts[0], "."), _read_digits(parts[0], ",")
    if parts[1]:
        as_point = None if as_point is None else -as_point
        as_comma = None if as_comma is None else -as_comma
    return as_point, as_comma


def _has_comma(as_point: float, as_comma: float) -> bool:
    """Return whether a comma makes the difference: ``1,200`` is 1200 or 1.2."""
    return abs(as_point) > abs(as_comma)


def _divides_thousands(cell: str, decimal: Sign | None) -> bool:
    """Return whether ``1.200`` is 1200, if *decimal* is before the decimals elsewhere."""
    as_point, as_comma = _read_both_ways(cell)
    if decimal is None or as_point is None or as_comma is None or as_point == as_comma:
        return False
    return _has_comma(as_point, as_comma) == (decimal == ".")


@dataclass(slots=True)
class AmountFinder:
    """Finds out from the amounts of a column how it writes them.

    Attributes:
        others: How many texts are no amount that can be read.
        other: The first one of them.
        has_ratios: Whether one of them is a ratio or a score, such as ``16:9``.
        open_clock: The first time that can be hours or minutes, such as ``59:12``.
        has_full_clocks: Whether it has others, such as ``1:02:45`` and ``9:30 AM``.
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
    other: str = ""
    has_ratios: bool = False
    open_clock: str = ""
    has_full_clocks: bool = False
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
        as_point, as_comma = _read_both_ways(cell)
        if as_point is None and as_comma is None:
            self.others += 1
            self.other = self.other or cell
            self.has_ratios = self.has_ratios or is_ratio(cell)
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
            self.with_comma += _has_comma(as_point, as_comma)
            self.with_point += not _has_comma(as_point, as_comma)

    def is_readable(self) -> bool:
        """Return whether all texts are amounts that can be compared with each other."""
        is_clear = not (self.only_point and self.only_comma)
        # Beside 2 kg and 500 g, nobody knows what 3 is, and beside 10%, 10 isn't the same.
        has_shares = any(unit.name == "%" for unit in self.known_units)
        is_known = not self.units[None] or (len(self.known_units) < 2 and not has_shares)
        can_compare = are_of_one_kind(self.known_units) and is_known
        is_clear = is_clear and not self.mixes_clocks
        return not self.others and not self.has_codes and can_compare and is_clear

    @property
    def mixes_clocks(self) -> bool:
        """Whether it has ``1:02:45`` and ``59:12``, which is mostly less than an hour there."""
        return bool(self.open_clock) and self.has_full_clocks

    @property
    def known_units(self) -> list[Unit]:
        """The units, those first that most amounts have."""
        written = [unit for unit, _ in self.units.most_common() if unit]
        meant = self.find_meanings(written)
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


class _Place(NamedTuple):
    """Where a text comes in the order of a column."""

    rank: int
    key: float | str
    unit: Unit | None = None


class AmountReader:
    """Reads the amounts in the files of one question, for its calculations and its order.

    Attributes:
        unread: Texts in which ``to_number`` found no number.
        zeros: Texts that SQLite counted as 0 in a sum.
        mistake: Why an amount can't be read, and what to change, or empty.
        has_conflicts: Whether two columns write the same text for different numbers.
        keeps_units_apart: Whether the question sees itself to the units.
        quoted: The texts that it has in quotes. They are written like the amounts in the files.
    """

    def __init__(self) -> None:
        self.unread: set[str] = set()
        self.zeros: set[str] = set()
        self.mistake = ""
        self.has_conflicts = False
        self.keeps_units_apart = False
        self.quoted: Collection[str] = ()
        self._units: dict[str, tuple[str, list[Unit]]] = {}  # Each column and its units.
        self._meant: dict[Unit, Unit | None] = {}  # An m that is a minute, for example.
        self._seen: set[Unit] = set()  # Those of the amounts that became numbers.
        self._known: dict[str, float | None] = {}  # What can be read in two ways, by its column.
        self._undecided: set[str] = set()  # The same, but in columns that don't tell.
        self._decimals: set[Sign] = set()
        self._places: dict[str, _Place] = {}

    def learn(self, cell: str, decimal: Sign | None) -> None:
        """Note what a cell means, by the sign that its column has before the decimals.

        Args:
            cell: The cell.
            decimal: The sign, or None if the column doesn't tell. Then ``3.500`` has no number.
        """
        if decimal:
            self._decimals.add(decimal)
        if not _THREE_DIGITS.search(cell):
            return
        as_point, as_comma = _read_both_ways(cell)
        if as_point is None or as_comma is None or as_point == as_comma:
            return
        if not decimal:
            self._undecided.add(cell)
            return
        value = as_point if decimal == "." else as_comma
        if self._known.setdefault(cell, value) != value:
            self._known[cell] = None
            self.has_conflicts = True

    def leave_open(self, cell: str) -> None:
        """Note that nothing tells whether ``59:12`` begins with hours or with minutes."""
        if (whole := read_whole(cell)) and whole.is_open:
            self._undecided.add(cell)

    def learn_units(self, name: str, writing: AmountFinder) -> None:
        """Note which units a column has. Files that have a column in common add to it.

        Args:
            name: The column, as a question has to write it.
            writing: How it writes its amounts.
        """
        known = self._units.setdefault(name.lower(), (name, []))[1]
        known += [unit for unit in writing.known_units if unit not in known]
        self._meant |= writing.find_meanings([unit for unit in writing.units if unit])

    def find_unit_of(self, amount: str) -> Unit | None:
        """Return the unit of an amount, by what its column means with it."""
        unit = find_unit_of(amount)
        if unit is None or any(unit in units for _, units in self._units.values()):
            return unit
        return self._meant.get(unit, unit)

    @property
    def has_mixes(self) -> bool:
        """Whether a column has amounts with different units."""
        return any(len(units) > 1 for _, units in self._units.values())

    def find_mix(self, unit: Unit | None) -> tuple[str, list[Unit]] | None:
        """Return the column that has a unit beside others, with all its units."""
        mixes = (mix for mix in self._units.values() if len(mix[1]) > 1)
        return next((mix for mix in mixes if unit in mix[1]), None)

    def compare(self, first: str, second: str) -> int:
        """Return the order of two cells for SQLite: by their numbers, and then other texts."""
        one, other = self._find_place(first), self._find_place(second)
        if one.unit is not other.unit and one.unit != other.unit and one.rank == other.rank == 0:
            one, other = self._convert(one, other)
        return (one[:2] > other[:2]) - (one[:2] < other[:2])

    def _convert(self, one: _Place, other: _Place) -> tuple[_Place, _Place]:
        """Give two amounts the same unit. A number without one has that of the other."""
        if one.unit is None or other.unit is None:
            mix = self.find_mix(one.unit or other.unit)
        elif are_of_one_kind((one.unit, other.unit)):
            return tuple(place._replace(key=_measure(place)) for place in (one, other))  # type: ignore[return-value]
        else:
            mix = self.find_mix(one.unit) or ("...", [one.unit, other.unit])
        if mix:
            self.mistake = describe_mix(*mix)
        return one, other

    def _find_place(self, text: str) -> _Place:
        place = self._places.get(text)
        if place is None:
            if len(self._places) >= _MOST_KEPT:
                self._places.clear()
            number = self._read(text, is_from_question=True)
            if number is not None:
                place = _Place(0, number, self.find_unit_of(text))
            else:
                place = _Place(1 if text else -1, text)
            self._places[text] = place
        return place

    def find_number(self, cell: str) -> float | None:
        """Return the number in a cell, or None if it has none or could have two."""
        before = self.mistake
        number = self._read(cell.strip(), is_from_question=False)
        self.mistake = before
        return number

    def find_size(self, cell: str) -> float | None:
        """Return the number in a cell, in the smallest unit if there are several of a kind."""
        number, unit = self.find_number(cell), self.find_unit_of(cell)
        if number is None or unit is None or not (self.find_mix(unit) or self.asks_beside(unit)):
            return number
        return _measure(_Place(0, number, unit))

    def asks_beside(self, unit: Unit) -> bool:
        """Return whether the question names an amount in another unit of the same kind."""
        asked = (self.find_unit_of(text) for text in self.quoted)
        return any(other and other.kind == unit.kind and other != unit for other in asked)

    def to_number(self, value: Value, decimal: Value = None) -> Value:
        """Return the number in an amount, or None if it has none.

        Args:
            value: The amount.
            decimal: The sign before the decimals, or the unit that the number should have.

        Raises:
            ValueError: If it can be read in two ways, if amounts with different units would
                count as equal, or if *decimal* is neither.
        """
        if not isinstance(value, str):
            return None if isinstance(value, bytes) else value
        text = value.strip()
        if is_missing(text):
            return None
        if decimal is None:
            number = self._read(text, is_from_question=False)
            self._note_unit(text)
        elif decimal in (".", ","):
            number = read_amount(text, cast("Sign", decimal))
            self._note_unit(text)
        elif decimal in (HOURS_FIRST, MINUTES_FIRST):
            number = convert_clock(text, decimal)
        elif wanted := find_unit(str(decimal)):
            number = self._read_as(text, wanted)
        else:
            number, self.mistake = None, _WRONG_SIGN
        if number is None and self.mistake:
            raise ValueError(self.mistake)
        if number is None:
            self.unread.add(text[:_MOST_CHARS_SHOWN])
        return number

    def unit_of(self, value: Value) -> Value:
        """Return the unit of an amount, or None if it has none."""
        text = value.strip() if isinstance(value, str) else ""
        unit = self.find_unit_of(text) if is_amount(text) else None
        return unit.name if unit else None

    def _note_unit(self, text: str) -> None:
        """Note the unit of an amount that becomes a number, and whether another one did before."""
        unit = self.find_unit_of(text)
        if self.keeps_units_apart or unit is None or unit in self._seen or not is_amount(text):
            return
        self._seen.add(unit)
        for name, units in self._units.values():
            if len(self._seen.intersection(units)) > 1:
                self.mistake = describe_mix(name, units)
                raise ValueError(self.mistake)

    def _read_as(self, text: str, wanted: Unit) -> float | None:
        """Return the number that an amount has in another unit."""
        whole = read_whole(text)
        if whole and whole.is_open and not self.find_mix(wanted):
            self.mistake = f"{text!r} has no unit. Use {describe_clock('...', text)}."
            return None
        is_hours = whole and not (whole.unit or whole.is_open)
        unit = find_unit("h") if is_hours else self.find_unit_of(text)
        number = self._read(text, is_from_question=False)
        if number is None or unit == wanted:
            return number
        if unit is None:  # The other amounts say what it is, if they agree.
            return None if self.find_mix(wanted) else number
        if not are_of_one_kind((unit, wanted)):
            self.mistake = f"{text[:_MOST_CHARS_SHOWN]!r} can't be converted to {wanted.name}."
            return None
        return round(number * unit.size / wanted.size, _DIGITS_KEPT)

    def _read(self, text: str, *, is_from_question: bool) -> float | None:
        """Return the number in *text*, and note it as unclear if there could be two.

        Args:
            text: The text.
            is_from_question: Whether it can be a number that SQLite made a text to compare it.
        """
        decimal = next(iter(self._decimals)) if len(self._decimals) == 1 else None
        is_undecided = text in self._undecided and not _divides_thousands(text, decimal)
        if text in self._known or is_undecided:
            value = self._known.get(text)
            if value is None:
                self._note_unclear(text)
            return value
        is_written = decimal == "," and (not is_from_question or text in self.quoted)
        if NUMBER.fullmatch(text) and not is_written:
            return float(text)
        if decimal and (value := read_amount(text, decimal)) is not None:
            return value
        as_point, as_comma = _read_both_ways(text)
        if as_point is None or as_comma is None:
            return as_comma if as_point is None else as_point
        if as_point != as_comma and not _has_comma(as_point, as_comma):
            self._note_unclear(text)
            return None
        return as_point

    def _note_unclear(self, text: str) -> None:
        advice = describe_reading("...", text, None, is_unclear=True)
        self.mistake = (
            f"The files don't tell how to read {text[:_MOST_CHARS_SHOWN]!r}. Use {advice}."
        )


def _measure(place: _Place) -> float:
    """Return an amount in the smallest unit of its kind."""
    size = place.unit.size if place.unit else 1
    return round(float(place.key) * size, _DIGITS_KEPT)


def describe_reading(name: str, amount: str, decimal: Sign | None, *, is_unclear: bool) -> str:
    """Return how a question gets the number in an amount.

    Args:
        name: The column, as a question has to write it.
        amount: One of its amounts.
        decimal: The sign before its decimals, or None if the amounts don't tell.
        is_unclear: Whether *amount* could be two different numbers.
    """
    if is_unclear and read_whole(amount):
        return describe_clock(name, amount)
    shown = repr(amount[:_MOST_CHARS_SHOWN])
    as_point, as_comma = _read_both_ways(amount)
    if is_unclear and decimal is None and as_point is not None and as_comma is not None:
        return (
            f"to_number({name}, ',') if {shown} is {as_comma:.15g}, or to_number({name}, '.') if "
            f"it is {as_point:.15g}"
        )
    value = as_comma if decimal == "," or as_point is None else as_point
    return f"to_number({name})" + (f", which is {value:.15g} for {shown}" if value else "")
