"""Find columns of versions and of places in a list, such as ``1.10`` in a bill of quantities.

As numbers, ``1.1`` and ``1.10`` are the same, and as texts, ``3.10`` comes before ``3.9``. Such
columns have an order of their own, which goes by the parts between the points.
"""

from __future__ import annotations

import re
from functools import lru_cache

_DOTTED = re.compile(
    r"v?[0-9]+(?:\.[0-9]+)*(?P<letters>[-_. ]?[a-z]+[-_. ]?[0-9]*)?", re.IGNORECASE
)
_HAS_A_ZERO = re.compile(r"\.0[0-9]")  # 1.05 is a number, or sorted in both ways.
_GROUPED = re.compile(r"[0-9]{1,3}(?:\.[0-9]{3})+(?:\.[0-9]{1,2})?")  # 1.200.000 and 1.234.50
_PLACE = re.compile(
    r"(?<![^\W\d_])(?:pos(?:ition)?s?|nr|no|ref|lfd|wbs|item|task|section|chapter|clause|"
    r"article|paragraph|kapitel|abschnitt|artikel|punkt|ziffer|gliederung|rule)(?![^\W\d_])|\u00a7",
    re.IGNORECASE,
)
_VERSION = re.compile(
    r"(?i:(?<![a-z])(?:versions?|releases?|ver|firmware|kernel|sdk|python|node(?:js)?|php|android|"
    r"ios|macos)(?![a-z]))|(?<=[a-z])(?:Version|Release)(?![a-z])"
)
# The price of an item is no item, and a position in metres is no place in a list.
_MEASURE = re.compile(
    r"(?<![^\W\d_])(?:prices?|costs?|fees?|amounts?|totals?|sums?|values?|rates?|scores?|hours?|"
    r"minutes?|seconds?|time|duration|ph|temp(?:erature)?|length|width|height|depth|size|weight|distance|dose|count|"
    r"preis|kosten|betrag|summe|wert|stunden|dauer|l\u00e4nge|breite|h\u00f6he|gewicht|menge|prix|"
    r"precio|costo|mm|cm|m|km|g|kg|s|h|eur|usd)(?![^\W\d_])|[%\u20ac$\u00a3]"
)
_NEXT_WORD = re.compile(r"(?<=[a-z])(?=[A-Z])")  # In releasePrice.
_BEFORE_A_RELEASE = re.compile(
    r"(?:rc|alpha|beta|dev|pre|preview|snapshot|nightly|canary)(?![a-z])|[ab](?=[0-9])"
)
_CELLS_TO_LOOK_AT = 2_000
_LEAST_IN_A_LIST = 5  # Three numbers can rise from place to place by chance.
_DECIMALS_OF_A_PRICE = 2


class DottedFinder:
    """Finds out whether the cells of a column are versions or places in a list, and no numbers.

    Attributes:
        example: The first cell with a point.
    """

    def __init__(self) -> None:
        self.example = ""
        self._cells = 0
        self._last = ""
        self._texts: dict[float, str] = {}  # The first text for each number.
        self._deep_ones = 0  # Such as 1.10.2.
        self._pointed_ones = 0
        self._priced_ones = 0  # Those with two decimals, such as 3.50.
        self._first_parts: set[str] = set()  # In front of the point.
        self._has_parts_of_one = False  # Whether there is one like 0.25.
        self._has_tens = False  # Whether there is one like 1.10, and one like 1.9.
        self._has_ones = False
        self._is_grouped = True  # Whether each point can divide thousands.
        self._has_letters = False
        self._has_others = False
        self._has_twins = False  # Whether there are 1.1 and 1.10.
        self._falls = False  # Whether 1.10 follows on 1.9.
        self._rises = True
        self._goes_by_steps = True

    def add(self, cell: str) -> None:
        """Look at a cell, unless it is clear already."""
        if self._has_others or self._cells >= _CELLS_TO_LOOK_AT:
            return
        self._cells += 1
        found = _DOTTED.fullmatch(cell)
        if not found:
            self._has_others = True
            return
        if "." in cell:
            self.example = self.example or cell
            self._is_grouped &= bool(_GROUPED.fullmatch(cell))
        self._has_letters |= bool(found["letters"]) or not cell[0].isdigit()
        if not self._has_letters:
            self._add_number(cell)

    def _add_number(self, cell: str) -> None:
        points = cell.count(".")
        self._deep_ones += points > 1 and not _GROUPED.fullmatch(cell)
        self._pointed_ones += points > 0
        if points:
            self._first_parts.add(cell[: cell.index(".")])
        self._has_parts_of_one |= points == 1 and cell.startswith("0.")
        if points == 1:
            decimals = len(cell) - cell.index(".") - 1
            self._priced_ones += decimals == _DECIMALS_OF_A_PRICE
            self._has_ones |= decimals == 1
            self._has_tens |= decimals > 1 and cell.endswith("0")
        if points <= 1:
            self._has_twins |= self._texts.setdefault(float(cell), cell) != cell
        if self._last and self._rises:
            last, parts = _read_parts(self._last), _read_parts(cell)
            self._rises = parts >= last and not _HAS_A_ZERO.search(cell)
            self._goes_by_steps &= _is_next(last, parts)
            are_numbers = max(points, self._last.count(".")) <= 1
            self._falls |= are_numbers and parts > last and float(cell) < float(self._last)
        self._last = cell

    def are_codes(self, name: str, *, is_version: bool, has_points: bool) -> bool:
        """Return whether 1.1 and 1.10 are different in the column.

        Args:
            name: The name of the column.
            is_version: Whether that speaks of versions.
            has_points: Whether some of its cells are numbers with a point.
        """
        if self._has_others or not self._cells:
            return is_version and has_points
        if is_version:
            return bool(has_points or self._deep_ones or self._has_letters)
        if self._has_letters or self._is_grouped:
            return False
        is_a_list = self._rises and self._falls
        # Nobody writes the number 1.1 as 1.10 beside 1.9.
        has_tens = self._has_tens and self._has_ones and self._cells >= _LEAST_IN_A_LIST
        can_be_a_place = not self._has_parts_of_one or (is_a_list and has_tens)
        is_place = _names(_PLACE, name) and can_be_a_place and (is_a_list or self._has_twins)
        is_numbered = is_a_list and (self._goes_by_steps or has_tens) and not _is_a_measure(name)
        return self._are_deep(name) or is_place or is_numbered

    def _are_deep(self, name: str) -> bool:
        """Return whether enough cells are like 1.10.2. Among prices, 12.7.5 is a mistake."""
        if not self._deep_ones:
            return False
        flat_ones = self._pointed_ones - self._deep_ones
        are_prices = 0 < flat_ones == self._priced_ones and len(self._first_parts) > 1
        are_numbers = are_prices or _is_a_measure(name)
        is_most = self._deep_ones * 2 >= self._pointed_ones
        return is_most or self._rises or _names(_PLACE, name) or not are_numbers


def names_a_version(name: str) -> bool:
    return _names(_VERSION, name)


def _names(kind: re.Pattern[str], name: str) -> bool:
    """Return whether a column has that kind of codes by its name, and not a measure of them."""
    return bool(kind.search(name)) and not _is_a_measure(name)


def _is_a_measure(name: str) -> bool:
    return bool(_MEASURE.search(_NEXT_WORD.sub(" ", name).lower()))


def _read_parts(cell: str) -> tuple[int, ...]:
    return tuple(map(int, cell.split(".")))


def _is_next(last: tuple[int, ...], parts: tuple[int, ...]) -> bool:
    """Return whether a place can follow right on another one, as 1.10 on 1.9 and 2 on 1.10."""
    for depth, (one, other) in enumerate(zip(last, parts, strict=False)):
        if one != other:
            return other == one + 1 and all(part <= 1 for part in parts[depth + 1 :])
    return len(parts) >= len(last) and all(part <= 1 for part in parts[len(last) :])


def compare_parts(first: str, second: str) -> int:
    """Compare two codes by their parts, for SQLite. Only the same texts are equal."""
    if first == second:
        return 0
    one, other = (split_code(first), first), (split_code(second), second)
    return (one > other) - (one < other)


@lru_cache(maxsize=50_000)
def split_code(code: str) -> tuple[tuple[int, int, str], ...]:
    """Return the parts of a code. The end of it is above a ``-rc1`` and below another part."""
    parts = re.findall(r"[0-9]+|[^0-9.]+", re.sub(r"^v(?=[0-9])", "", code.lower().strip()))
    found = []
    for place, part in enumerate(parts):
        if part.isdecimal():
            found.append((2, int(part), ""))
            continue
        word = part.strip("-_ ")
        is_before = _BEFORE_A_RELEASE.match(word + "0" * (place + 1 < len(parts)))
        found.append((0 if is_before else 3, 0, word))
    return (*found, (1, 0, ""))
