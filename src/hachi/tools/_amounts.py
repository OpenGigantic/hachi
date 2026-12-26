"""Read amounts that are written for people, such as ``1,200.50 €``, ``1.200,50``, and ``(300)``.

``1,200`` is 1200 in one country and 1.2 in another. The other amounts of the same column mostly
tell which one it is. Where they don't, nothing here guesses.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

from hachi.tools._parts_of_amounts import (
    HOURS_FIRST,
    MINUTES_FIRST,
    convert_clock,
    describe_clock,
    read_whole,
)
from hachi.tools._short_numbers import write_cents, write_out
from hachi.tools._units import (
    HOUR,
    MINUTE,
    Unit,
    are_of_one_kind,
    convert,
    describe_mix,
    find_currency,
    find_unit,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from hachi.tools._amount_writing import AmountFinder
    from hachi.tools._mixed_times import UnlikeNumber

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
_MOST_DIGITS = 15  # Of more, a number loses the last ones, so two ids would be the same.
_THREE_DIGITS = re.compile(r"[.,][0-9]{3}(?![0-9])")
_NO_VALUE = frozenset({"", "-", "n/a", "na", "nan", "none", "null"})
_WORD = re.compile(r"\s*[^\W\d_]+\.?$")  # A unit that only its column knows.
_SIGNS = (".", ",")
# Beside other currencies, a $ is a US dollar. Alone, it can be any of these.
_DOLLARS = frozenset({"AUD", "CAD", "NZD", "HKD", "SGD", "MXN", "TWD", "ARS", "CLP", "COP"})
_YEN = "\u00a5"
_CODES_OF_YEN = frozenset({"JPY", "CNY"})
_WRONG_SIGN = (
    "The second value of to_number is the sign before the decimals, '.' or ',', or a unit "
    "such as 'kg'. For both, write to_number(price, 'kg', '.'). Without them, to_number(price) is "
    "mostly enough."
)
_IN_TWO_UNITS = (
    "{number!r} has no unit, and by the other cells, it has another one in each column of this "
    "question. Ask about one of them at a time."
)
_DIGITS_KEPT = 6  # Behind the point.
_MOST_KEPT = 100_000
_MOST_CHARS_SHOWN = 30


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


def read_both_ways(cell: str) -> tuple[float | None, float | None]:
    """Return the number in an amount with a point before the decimals, and that with a comma."""
    if whole := read_whole(cell.strip()):
        return whole.number, whole.number
    if not (parts := _split(cell)):
        return None, None
    as_point, as_comma = _read_digits(parts[0], "."), _read_digits(parts[0], ",")
    if parts[1]:
        as_point = None if as_point is None else -as_point
        as_comma = None if as_comma is None else -as_comma
    return as_point, as_comma


def has_comma(as_point: float, as_comma: float) -> bool:
    """Return whether a comma makes the difference: ``1,200`` is 1200 or 1.2."""
    return abs(as_point) > abs(as_comma)


def _divides_thousands(cell: str, decimal: Sign | None) -> bool:
    """Return whether ``1.200`` is 1200, if *decimal* is before the decimals elsewhere."""
    as_point, as_comma = read_both_ways(cell)
    if decimal is None or as_point is None or as_comma is None or as_point == as_comma:
        return False
    return has_comma(as_point, as_comma) == (decimal == ".")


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
        pointed_times: The numbers in the files, such as 7.3, that can be times with a point.
        asked_units: For each unit that the question wants, those of the columns it asks for.
    """

    def __init__(self) -> None:
        self.unread: set[str] = set()
        self.zeros: set[str] = set()
        self.mistake = ""
        self.has_conflicts = False
        self.keeps_units_apart = False
        self.quoted: Collection[str] = ()
        self.pointed_times: set[Value] = set()
        self.asked_units: Mapping[Unit, Collection[Unit | None]] = {}
        self._units: dict[str, tuple[str, list[Unit]]] = {}  # Each column and its units.
        self._words: tuple[str, ...] = ()  # Units that aren't listed, from the columns.
        self._meant: dict[Unit, Unit | None] = {}  # An m that is a minute, for example.
        self._seen: set[Unit] = set()  # Those of the amounts that became numbers.
        self._known: dict[str, float | None] = {}  # What can be read in two ways, by its column.
        self._undecided: set[str] = set()  # The same, but in columns that don't tell.
        self._unlike: dict[str, UnlikeNumber] = {}  # What to say about 45 and 0:45 in a column.
        self._clocks: dict[bool, set[str]] = {}  # Whether each is beside others such as 45 min.
        self._hours: set[str] = set()  # Numbers beside 7:30, where 7.25 is no time.
        self._open_hours: set[str] = set()  # 1.30 h beside 45 min can be 78 or 90 minutes.
        self._beside: dict[str, tuple[Unit | None, ...]] = {}  # What 750 is beside 500 g.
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
        as_point, as_comma = read_both_ways(cell)
        if as_point is None or as_comma is None or as_point == as_comma:
            return
        if not decimal:
            self._undecided.add(cell)
            return
        value = as_point if decimal == "." else as_comma
        if self._known.setdefault(cell, value) != value:
            self._known[cell] = None
            self.has_conflicts = True

    def learn_time(self, cell: str, writing: AmountFinder) -> None:
        """Note what a cell in a column of times means, or that nothing tells.

        Args:
            cell: The cell, such as ``59:12``, which can begin with hours or with minutes.
            writing: How the column writes its amounts.
        """
        whole, is_number = read_whole(cell), NUMBER.fullmatch(cell) is not None
        is_in_hours = ":" not in cell and find_unit_of(cell) == HOUR
        if writing.has_decimal_hours and (is_number or is_in_hours):
            self._hours.add(cell)
        elif is_in_hours and "." in cell and writing.has_other_times:
            self._open_hours.add(cell)
        if writing.unlike and (is_number or (whole and whole.is_open)):
            self._unlike[cell] = writing.unlike
            self._undecided.add(cell)
        elif whole and whole.is_open and writing.has_unclear_times:
            self._undecided.add(cell)

    def learn_clock(self, cell: str, writing: AmountFinder) -> None:
        """Note a time such as ``9:30 AM``, which is no amount in hours like ``1:02:45``."""
        self._clocks.setdefault(writing.has_other_times, set()).add(cell)

    def learn_plain(self, cell: str, unit: Unit | None) -> None:
        """Note what a number without a unit is by the others in its column, or None for nothing."""
        if find_unit_of(cell) is None and read_whole(cell) is None:
            known = self._beside.get(cell, ())
            self._beside[cell] = known if unit in known else (*known, unit)

    def _find_unit_beside(self, text: str, wanted: Unit) -> Unit | None:
        """Return the unit of a plain number by its column, or None if nothing tells.

        Args:
            text: The number.
            wanted: The unit that a question wants. In a price, 2 isn't what it calls 2 grams.
        """
        units = self._beside.get(text, (wanted,))
        alike = [unit for unit in units if unit is None or are_of_one_kind((unit, wanted))]
        alike = alike or list(units)
        if len(alike) > 1:
            asked = self.asked_units.get(wanted, frozenset())
            alike = [unit for unit in alike if unit in asked] if len(asked) == 1 else alike
        if len(alike) == 1:
            return alike[0]
        self.mistake = _IN_TWO_UNITS.format(number=text[:_MOST_CHARS_SHOWN])
        return None

    def learn_units(self, name: str, writing: AmountFinder) -> None:
        """Note which units a column has. Files that have a column in common add to it.

        Args:
            name: The column, as a question has to write it.
            writing: How it writes its amounts.
        """
        known = self._units.setdefault(name.lower(), (name, []))[1]
        known += [unit for unit in writing.known_units if unit not in known]
        self._meant |= writing.find_meanings([unit for unit in writing.units if unit])
        self._words += writing.own_words

    def find_unit_of(self, amount: str) -> Unit | None:
        """Return the unit of an amount, by what its column means with it."""
        unit = find_unit_of(amount)
        # Of 1:02:45 beside 45 min. Another column can have times of day.
        is_length = amount in self._clocks.get(True, ()) or False not in self._clocks
        if unit is None and ":" in amount and is_length and self.find_mix(HOUR):
            whole = read_whole(amount.strip())
            return HOUR if whole and not whole.is_open else None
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
            if number is not None:  # Beside a text, SQLite before 3.53 gives 15 digits of it.
                rounded = float(f"{number:.{_MOST_DIGITS}g}")
                place = _Place(0, rounded, self.find_unit_of(text))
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

    def to_number(self, value: Value, way: Value = None, second_way: Value = None) -> Value:
        """Return the number in an amount, or None if it has none.

        Args:
            value: The amount.
            way: The sign before the decimals, or the unit that the number should have.
            second_way: The other one of the two.

        Raises:
            ValueError: If it can be read in two ways, if amounts with different units would
                count as equal, or if *way* is neither a sign nor a unit.
        """
        if isinstance(value, (int, float)) and way in (HOURS_FIRST, MINUTES_FIRST):
            is_from_a_file = second_way is not None or value in self.pointed_times
            value = f"{value:.2f}" if is_from_a_file else value  # 7.3 was 7.30 there.
        if not isinstance(value, str):
            return None if isinstance(value, bytes) else value
        text = value.strip()
        if is_missing(text):
            return None
        sign = next((cast("Sign", each) for each in (way, second_way) if each in _SIGNS), None)
        others = [each for each in (way, second_way) if each is not None and each not in _SIGNS]
        if not others and (sign is None or second_way is None):
            number = self._read_by(text, sign)
            self._note_unit(text, sign)
        elif others and others[0] in (HOURS_FIRST, MINUTES_FIRST):
            number = self._read_time(text, *map(str, others))
        elif len(others) == 1 and (wanted := find_unit(str(others[0]))):
            number = self._read_as(text, wanted, sign)
        else:
            number, self.mistake = None, _WRONG_SIGN
        if number is None and self.mistake:
            raise ValueError(self.mistake)
        if number is None:
            self.unread.add(text[:_MOST_CHARS_SHOWN])
        return number

    def _read_time(self, text: str, form: str, plain: str = "") -> float | None:
        """Return the hours in a time or in an amount such as ``45 min``, or the minutes.

        Args:
            text: The text.
            form: ``h:mm`` for hours, or ``m:ss`` for minutes.
            plain: The unit of a number that has none.
        """
        wanted, unit = HOUR if form == HOURS_FIRST else MINUTE, find_unit(plain)
        if plain and (unit is None or unit.kind != HOUR.kind):
            self.mistake = _WRONG_SIGN
            return None
        if NUMBER.fullmatch(text):
            if unit is None and text in self._unlike:
                self._note_unclear(text, "")
                return None
            unit = unit or (wanted if text in self._hours else self._find_unit_beside(text, wanted))
            is_open = not plain and text not in self._hours
            if is_open and (unit is None or unit == wanted):
                return convert_clock(text, form) if unit else None
            return convert(float(text), unit or wanted, wanted)
        clock = convert_clock(text, form)
        unit = self.find_unit_of(text)
        # Without a 0.75 h beside it, 7.30 h can be half past seven.
        is_clock = clock is not None and form == HOURS_FIRST and text not in self._hours
        if is_clock or unit is None or unit.kind != HOUR.kind:
            return None if text in self._open_hours else clock
        number = self._read(text)
        return None if number is None else convert(number, unit, wanted)

    def unit_of(self, value: Value) -> Value:
        """Return the unit of an amount, or None if it has none."""
        text = value.strip() if isinstance(value, str) else ""
        unit = self.find_unit_of(text) if is_amount(text) else None
        return unit.name if unit else None

    def find_name(self, text: str) -> str:
        """Return what ``unit_of`` gives for amounts in a unit, or nothing if there are none.

        Args:
            text: The unit as a question writes it, such as ``USD`` for amounts with ``$``.
        """
        known = [unit for _, units in self._units.values() for unit in units]
        unit = find_unit(text)
        unit = self._meant.get(unit, unit) if unit else None
        if unit is None or unit in known:
            return unit.name if unit else ""
        signs = [each.name for each in known if each.is_money]
        if unit.name in _DOLLARS:
            return "$" if signs == ["$"] else ""
        return _YEN if unit.name in _CODES_OF_YEN and _YEN in signs else ""

    def _note_unit(self, text: str, sign: Sign | None) -> None:
        """Note the unit of an amount that becomes a number, and whether another one did before."""
        unit = self.find_unit_of(text)
        if self.keeps_units_apart or unit is None or unit in self._seen or not is_amount(text):
            return
        self._seen.add(unit)
        for name, units in self._units.values():
            if len(self._seen.intersection(units)) > 1:
                self.mistake = describe_mix(name, units, sign)
                raise ValueError(self.mistake)

    def _read_as(self, text: str, wanted: Unit, sign: Sign | None) -> float | None:
        """Return the number that an amount has in another unit."""
        whole = read_whole(text)
        if whole and whole.is_open and not self.find_mix(wanted):
            self.mistake = f"{text!r} has no unit. Use {self._describe_time(text)}."
            return None
        is_hours = whole and not (whole.unit or whole.is_open)
        unit = find_unit("h") if is_hours else self.find_unit_of(text)
        number = self._read_by(text, sign, wanted.name)
        if number is None or unit == wanted:
            return number
        if unit is None:  # The other amounts say what it is, if they agree.
            if self.find_mix(wanted):
                return None
            unit = self._find_unit_beside(text, wanted)
            if self.mistake:
                return None
        if unit is None or not are_of_one_kind((unit, wanted)):
            self.mistake = f"{text[:_MOST_CHARS_SHOWN]!r} can't be converted to {wanted.name}."
            return None
        return convert(number, unit, wanted)

    def _drop_own_word(self, text: str) -> str:
        """Return an amount without a unit that only its column knows."""
        if not self._words or not text.lower().endswith(self._words):
            return text
        word = next(word for word in self._words if text.lower().endswith(word))
        return text[: -len(word)].rstrip()

    def _read_by(self, text: str, sign: Sign | None, wanted: str = "") -> float | None:
        """Return the number in *text*, by the sign that the question gives, if it does."""
        if sign:
            return read_amount(self._drop_own_word(text), sign)
        return self._read(text, wanted=wanted)

    def _read(
        self,
        text: str,
        *,
        is_from_question: bool = False,
        wanted: str = "",
    ) -> float | None:
        """Return the number in *text*, and note it as unclear if there could be two.

        Args:
            text: The text.
            is_from_question: Whether it can be a number that SQLite made a text to compare it.
            wanted: The unit that the question asks for, if it does.
        """
        text = self._drop_own_word(text)
        decimal = next(iter(self._decimals)) if len(self._decimals) == 1 else None
        is_undecided = text in self._undecided and not _divides_thousands(text, decimal)
        if text in self._known or is_undecided:
            value = self._known.get(text)
            if value is None:
                self._note_unclear(text, wanted)
            return value
        is_written = decimal == "," and (not is_from_question or text in self.quoted)
        if NUMBER.fullmatch(text) and not is_written:
            return float(text)
        if decimal and (value := read_amount(text, decimal)) is not None:
            return value
        as_point, as_comma = read_both_ways(text)
        if as_point is None or as_comma is None:
            return as_comma if as_point is None else as_point
        if as_point != as_comma and not has_comma(as_point, as_comma):
            self._note_unclear(text, wanted)
            return None
        return as_point

    def _describe_time(self, text: str) -> str:
        unlike = self._unlike.get(text)
        return unlike.describe("...") if unlike else describe_clock("...", text)

    def _note_unclear(self, text: str, wanted: str) -> None:
        name = f"..., {wanted!r}" if wanted and not read_whole(text) else "..."
        is_time = text in self._unlike
        advice = (
            self._describe_time(text)
            if is_time
            else describe_reading(name, text, None, is_unclear=True)
        )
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
    as_point, as_comma = read_both_ways(amount if is_amount(amount) else _WORD.sub("", amount))
    if is_unclear and decimal is None and as_point is not None and as_comma is not None:
        return (
            f"to_number({name}, ',') if {shown} is {as_comma:.15g}, or to_number({name}, '.') if "
            f"it is {as_point:.15g}"
        )
    value = as_comma if decimal == "," or as_point is None else as_point
    return f"to_number({name})" + (f", which is {value:.15g} for {shown}" if value else "")
