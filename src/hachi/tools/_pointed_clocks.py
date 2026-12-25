"""Find columns of times that are written with a point, such as ``7.30 Uhr`` and ``07.30``.

As a number, ``7.30`` is 18 minutes after 7. So such a time gets a colon in the table, which each
function reads in the right way.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

_TIME = re.compile(
    r"(?P<hour>[01]?[0-9]|2[0-4])\.(?P<minute>[0-5][0-9])"
    r"(?P<word>\s?(?:uhr|hrs|hs|h|wib|wita|wit|[ap]\.?m\.?))?",
    re.IGNORECASE,
)
_NAMES_A_TIME = re.compile(
    r"(?<![^\W\d_])(?:start(?:s|ed)?|end(?:s|ed)?|begin(?:n|s)?|ende|anfang|uhrzeit|zeit|time|"
    r"mulai|selesai|jam|pukul|hora|inicio|heure|ora|inizio|fine|abfahrt|ankunft|departure|"
    r"arrival|opens?|closes?|clock)(?![^\W\d_])",
    re.IGNORECASE,
)
_CAN_NAME_A_TIME = re.compile(
    rf"{_NAMES_A_TIME.pattern}|(?<![^\W\d_])(?:von|bis|from|to|until|till|ab|in|out|de|a|da|dari|"
    r"sampai|kl|klo)(?![^\W\d_])",
    re.IGNORECASE,
)
_ONLY_MINUTES = frozenset({"05", "15", "35", "45", "55"})  # Half an hour is also 7.50.
_LEAST_CELLS = 2


class PointedClockFinder:
    """Finds out whether all cells of a column can be times with a point, and what tells that."""

    def __init__(self) -> None:
        self.can_be = True  # Whether each cell so far can be a time.
        self.is_certain = False  # Whether one can't be a number: 07.30, or 7.30 Uhr.
        self.has_quarters = False  # Whether the minutes look like those of a clock.
        self.cells = 0

    def add(self, cell: str) -> None:
        """Look at a cell, unless it is clear already."""
        if not self.can_be:
            return
        found = _TIME.fullmatch(cell)
        if not found:
            self.can_be = False
            return
        self.cells += 1
        self.is_certain |= bool(found["word"]) or (len(found["hour"]), cell[0]) == (2, "0")
        self.has_quarters |= found["minute"] in _ONLY_MINUTES


def find_pointed_clocks(names: Sequence[str], finders: Sequence[PointedClockFinder]) -> list[int]:
    """Return the places of the columns that have times with a point.

    Args:
        names: The names of the columns.
        finders: What looked at the cells of each one.
    """
    found = []
    for place, (name, finder) in enumerate(zip(names, finders, strict=True)):
        if not finder.can_be or finder.cells < _LEAST_CELLS:
            continue
        if finder.is_certain or (finder.has_quarters and _NAMES_A_TIME.search(name)):
            found.append(place)
    if not found:
        return []
    for place, (name, finder) in enumerate(zip(names, finders, strict=True)):
        can_be = finder.can_be and finder.cells >= _LEAST_CELLS
        if can_be and place not in found and _CAN_NAME_A_TIME.search(name):
            found.append(place)
    return found


def write_with_colon(cell: str) -> str:
    """Return ``7.30 Uhr`` as ``7:30 Uhr``, and any other text as it is."""
    return cell.replace(".", ":", 1) if _TIME.fullmatch(cell) else cell
