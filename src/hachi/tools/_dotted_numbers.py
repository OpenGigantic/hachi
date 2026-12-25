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
_GROUPED = re.compile(r"[0-9]{1,3}(?:\.[0-9]{3})+")  # 1.200.000
_PLACE = re.compile(
    r"(?<![^\W\d_])(?:pos(?:ition)?s?|nr|no|ref|lfd|wbs|item|task|section|chapter|clause|"
    r"article|paragraph|kapitel|abschnitt|artikel|punkt|ziffer|gliederung|rule)(?![^\W\d_])|\u00a7",
    re.IGNORECASE,
)
_VERSION = re.compile(
    r"(?i:(?<![a-z])(?:versions?|releases?|ver)(?![a-z]))|(?<=[a-z])(?:Version|Release)(?![a-z])"
)
# The price of an item is no item, and a position in metres is no place in a list.
_MEASURE = re.compile(
    r"(?<![^\W\d_])(?:prices?|costs?|fees?|amounts?|totals?|sums?|values?|rates?|scores?|hours?|"
    r"minutes?|seconds?|time|duration|length|width|height|depth|size|weight|distance|dose|count|"
    r"preis|kosten|betrag|summe|wert|stunden|dauer|l\u00e4nge|breite|h\u00f6he|gewicht|menge|prix|"
    r"precio|costo|mm|cm|m|km|g|kg|s|h|eur|usd)(?![^\W\d_])|[%\u20ac$\u00a3]"
)
_NEXT_WORD = re.compile(r"(?<=[a-z])(?=[A-Z])")  # In releasePrice.
_BEFORE_A_RELEASE = re.compile(
    r"(?:rc|alpha|beta|dev|pre|preview|snapshot|nightly|canary)(?![a-z])|[ab](?=[0-9])"
)
_CELLS_TO_LOOK_AT = 2_000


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
        self._has_parts_of_one = False  # Whether there is one like 0.25.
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
        self._has_parts_of_one |= points == 1 and cell.startswith("0.")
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
        has_its_order = (is_a_list or self._has_twins) and not self._has_parts_of_one
        is_place = _names(_PLACE, name) and has_its_order
        # One price like 1.234.50 among others is a mistake there.
        are_deep = self._deep_ones * 2 >= self._pointed_ones or self._rises
        is_deep = self._deep_ones > 0 and (are_deep or _names(_PLACE, name))
        is_numbered = is_a_list and self._goes_by_steps and not _is_a_measure(name)
        return is_deep or is_place or is_numbered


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
    one, other = (_split(first), first), (_split(second), second)
    return (one > other) - (one < other)


@lru_cache(maxsize=50_000)
def _split(code: str) -> tuple[tuple[int, int, str], ...]:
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
