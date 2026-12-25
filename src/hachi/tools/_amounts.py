"""Read amounts that are written for people, such as ``1,200.50 €``, ``1.200,50``, and ``(300)``.

``1,200`` is 1200 in one country and 1.2 in another. The other amounts of the same column mostly
tell which one it is. Where they don't, nothing here guesses.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    Value = str | bytes | int | float | None

Sign = Literal[".", ","]

DATE = re.compile(r"[0-9][-/:][0-9]|[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2,4}")
NUMBER = re.compile(
    r"-?(?:(?:0|[1-9][0-9]{0,17})(?:\.[0-9]+)?|\.[0-9]{1,17})(?:[eE][+-]?[0-9]{1,2})?"
)
_SIDES = frozenset({"CR", "DR"})  # They say whether the amount was received or paid.
# People also write the apostrophe of 1'200 as U+2019, and a minus as U+2212.
_AMOUNT_SIGNS = re.compile(r"[0-9.,'\u2019%+()\-\u2212\s]")
_CURRENCIES = frozenset({"EUR", "USD", "INR", "GBP", "RS", "CHF", "JPY", "CNY", "KR"}) | _SIDES
_PARTS = re.compile(r"(?P<before>[^0-9]*)(?P<number>[0-9][0-9.,'\u2019\s]*)(?P<after>[^0-9]*)")
_CODE = re.compile(r"\+?0[0-9]")
_THREE_DIGITS = re.compile(r"[.,][0-9]{3}(?![0-9])")
_NO_VALUE = frozenset({"", "-", "n/a", "na", "nan", "none", "null"})
_WRONG_SIGN = (
    "The second value of to_number is the sign before the decimals, '.' or ','. Without it, "
    "to_number(price) is mostly enough."
)
_MOST_KEPT = 100_000
_MOST_CHARS_SHOWN = 30


def is_missing(cell: str) -> bool:
    """Return whether a cell says that there is no value."""
    return cell.lower() in _NO_VALUE


def is_amount(cell: str) -> bool:
    """Return whether the cell is an amount in a form for people, such as ``1.200,50 €``."""
    if not any(sign.isdigit() for sign in cell) or DATE.search(cell):
        return False
    rest = _AMOUNT_SIGNS.sub("", cell)
    return all(unicodedata.category(sign) == "Sc" for sign in rest) or rest.upper() in _CURRENCIES


def read_unit(amount: str) -> str:
    """Return what is beside the number in an amount, such as ``%`` and ``€``."""
    return re.sub(r"^[-+\u2212]|[0-9.,'\u2019()\s]", "", amount)


def read_amount(cell: str, decimal: Sign) -> float | None:
    """Return the number in an amount, or None if it isn't one that is written with *decimal*.

    An amount in brackets, with a minus on either side, or with ``DR`` is below zero.

    Args:
        cell: The amount.
        decimal: The sign before the decimals. The other one, a space, and an apostrophe divide
            the thousands.
    """
    text = cell.strip()
    is_in_brackets = text.startswith("(") and text.endswith(")")
    found = _PARTS.fullmatch(text[1:-1] if is_in_brackets else text)
    if not found or not is_amount(text) or found["before"].strip() in (".", ","):
        return None
    number, after = found["number"].rstrip(" '\u2019\u00a0\u202f"), found["after"]
    if number[-1] in ".,":  # Such as 1.200,- and 12.
        number, after = number[:-1], after.lstrip("-\u2212")
    value = _read_digits(number, decimal)
    beside = found["before"] + after
    minuses = beside.count("-") + beside.count("\u2212") + is_in_brackets
    if value is None or minuses > 1:
        return None
    is_debit = read_unit(text).upper().endswith("DR")
    return -value if minuses or is_debit else value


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
    return read_amount(cell, "."), read_amount(cell, ",")


def _has_comma(as_point: float, as_comma: float) -> bool:
    """Return whether a comma makes the difference: ``1,200`` is 1200 or 1.2."""
    return abs(as_point) > abs(as_comma)


@dataclass(slots=True)
class AmountFinder:
    """Finds out from the amounts of a column how it writes them.

    Attributes:
        others: How many texts are no amount that can be read.
        only_point: How many can only be read with a point before the decimals.
        only_comma: How many can only be read with a comma there.
        with_comma: How many are like ``1,200``, which could be 1200 or 1.2.
        with_point: How many are like ``1.200``.
        units: What is beside the numbers, such as ``€``.
        has_codes: Whether some digits are a name, such as ``0170 12345``.
        example: The first one that can be read in two ways.
    """

    others: int = 0
    only_point: int = 0
    only_comma: int = 0
    with_comma: int = 0
    with_point: int = 0
    units: set[str] = field(default_factory=set)
    has_codes: bool = False
    example: str = ""

    def add(self, cell: str) -> None:
        """Count a text that isn't a plain number."""
        as_point, as_comma = _read_both_ways(cell)
        if as_point is None and as_comma is None:
            self.others += 1
            return
        self.has_codes = self.has_codes or bool(_CODE.match(cell))
        self.units.update({read_unit(cell).upper().strip("-+\u2212")} - _SIDES - {""})
        if as_comma is None:
            self.only_point += 1
        elif as_point is None:
            self.only_comma += 1
        elif as_point != as_comma:
            self.example = self.example or cell
            self.with_comma += _has_comma(as_point, as_comma)
            self.with_point += not _has_comma(as_point, as_comma)

    def is_readable(self) -> bool:
        """Return whether all texts are amounts of the same kind."""
        is_clear = not (self.only_point and self.only_comma)
        return not self.others and not self.has_codes and len(self.units) < 2 and is_clear

    def find_decimal(self, separator: str) -> Sign | None:
        """Return the sign before the decimals, or None if the amounts don't tell.

        Args:
            separator: What is between two cells. A file with semicolons comes from a country
                that writes 1,5 and 1.200.
        """
        if self.only_point or self.only_comma:
            both = self.only_point and self.only_comma
            return None if both else "." if self.only_point else ","
        if self.with_comma and not self.with_point and separator != ";":
            return "."
        return "," if self.with_point and not self.with_comma and separator == ";" else None

    @property
    def is_unclear(self) -> bool:
        """Whether it has amounts like ``1.200``, and none that tells what they are."""
        return bool(self.with_comma or self.with_point) and not (self.only_point or self.only_comma)


class AmountReader:
    """Reads the amounts in the files of one question, for its calculations and its order.

    Attributes:
        unread: Texts in which ``to_number`` found no number.
        mistake: Why an amount can't be read, and what to change, or empty.
        has_conflicts: Whether two columns write the same text for different numbers.
    """

    def __init__(self) -> None:
        self.unread: set[str] = set()
        self.mistake = ""
        self.has_conflicts = False
        self._known: dict[str, float | None] = {}  # What can be read in two ways, by its column.
        self._decimals: set[Sign] = set()
        self._places: dict[str, tuple[int, float | str]] = {}

    def learn(self, cell: str, decimal: Sign) -> None:
        """Note what a cell means, by the sign that its column has before the decimals."""
        self._decimals.add(decimal)
        if not _THREE_DIGITS.search(cell):
            return
        as_point, as_comma = _read_both_ways(cell)
        if as_point is None or as_comma is None or as_point == as_comma:
            return
        value: float | None = as_point if decimal == "." else as_comma
        if self._known.setdefault(cell, value) != value:
            self._known[cell] = None
            self.has_conflicts = True

    def compare(self, first: str, second: str) -> int:
        """Return the order of two cells for SQLite: by their numbers, and then other texts."""
        one, other = self._find_place(first), self._find_place(second)
        return (one > other) - (one < other)

    def _find_place(self, text: str) -> tuple[int, float | str]:
        place = self._places.get(text)
        if place is None:
            if len(self._places) >= _MOST_KEPT:
                self._places.clear()
            number = self._read(text, is_from_question=True)
            place = (0, number) if number is not None else (1 if text else -1, text)
            self._places[text] = place
        return place

    def find_number(self, cell: str) -> float | None:
        """Return the number in a cell, or None if it has none or could have two."""
        before = self.mistake
        number = self._read(cell.strip(), is_from_question=False)
        self.mistake = before
        return number

    def to_number(self, value: Value, decimal: Value = None) -> Value:
        """Return the number in an amount, or None if it has none.

        Args:
            value: The amount.
            decimal: The sign before the decimals, if the question names it.

        Raises:
            ValueError: If it can be read in two ways, or *decimal* is no such sign.
        """
        if not isinstance(value, str):
            return None if isinstance(value, bytes) else value
        text = value.strip()
        if is_missing(text):
            return None
        if decimal is None:
            number = self._read(text, is_from_question=False)
        elif decimal in (".", ","):
            number = read_amount(text, cast("Sign", decimal))
        else:
            number, self.mistake = None, _WRONG_SIGN
        if number is None and self.mistake:
            raise ValueError(self.mistake)
        if number is None:
            self.unread.add(text[:_MOST_CHARS_SHOWN])
        return number

    def _read(self, text: str, *, is_from_question: bool) -> float | None:
        """Return the number in *text*, and note it as unclear if there could be two.

        Args:
            text: The text.
            is_from_question: Whether it can be a number that SQLite made a text to compare it.
        """
        if text in self._known:
            if self._known[text] is None:
                self._note_unclear(text)
            return self._known[text]
        decimal = next(iter(self._decimals)) if len(self._decimals) == 1 else None
        if NUMBER.fullmatch(text) and (is_from_question or decimal != ","):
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


def describe_reading(name: str, amount: str, decimal: Sign | None, *, is_unclear: bool) -> str:
    """Return how a question gets the number in an amount.

    Args:
        name: The column, as a question has to write it.
        amount: One of its amounts.
        decimal: The sign before its decimals, or None if the amounts don't tell.
        is_unclear: Whether *amount* could be two different numbers.
    """
    shown = repr(amount[:_MOST_CHARS_SHOWN])
    as_point, as_comma = _read_both_ways(amount)
    if is_unclear and decimal is None and as_point is not None and as_comma is not None:
        return (
            f"to_number({name}, ',') if {shown} is {as_comma:.15g}, or to_number({name}, '.') if "
            f"it is {as_point:.15g}"
        )
    value = as_comma if decimal == "," or as_point is None else as_point
    return f"to_number({name})" + (f", which is {value:.15g} for {shown}" if value else "")
