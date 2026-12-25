"""Read amounts that have more than one number: ``9:30``, ``2:15 PM``, and ``1h 30min``."""

from __future__ import annotations

import re
from functools import lru_cache
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._units import find_unit

if TYPE_CHECKING:
    from hachi.tools._units import Unit

_CLOCK = re.compile(
    r"(?P<minus>[-\u2212]?)(?P<whole>[0-9]{1,3}):(?P<minutes>[0-5][0-9])"
    r"(?::(?P<seconds>[0-5][0-9](?:\.[0-9]{1,6})?))?(?:\s?(?P<half>[AaPp])\.?[Mm]\.?)?"
)
_PART = re.compile(r"([0-9]{1,9}(?:\.[0-9]{1,6})?)\s?([^\W\d_]+)")
_PARTS = re.compile(rf"(?P<minus>[-\u2212]?)(?P<parts>{_PART.pattern}(?:,?\s?{_PART.pattern})+)")
_HOURS_OF_HALF_A_DAY = 12


class Whole(NamedTuple):
    """An amount as one number.

    Attributes:
        number: The number, such as 1.5 for ``1h 30min``.
        unit: The unit of the first part, or None for ``9:30``. That can be a time of day, hours,
            or minutes, so 9.5 is right for all of them.
    """

    number: float
    unit: Unit | None = None


@lru_cache(maxsize=10_000)
def read_whole(cell: str) -> Whole | None:
    """Return the number in an amount with several parts, or None if the cell is something else.

    Args:
        cell: The text, without spaces around it.
    """
    if ":" in cell:
        return _read_clock(cell)
    found = _PARTS.fullmatch(cell)
    if not found:
        return None
    names = [name for _, name in _PART.findall(found["parts"])]
    units = [find_unit(name) for name in names]
    if any(unit and unit.kind == "time" for unit in units):  # In 1h 30m, an m is no metre.
        units = [find_unit("min") if name == "m" else find_unit(name) for name in names]
    known = [unit for unit in units if unit]
    is_right = len(known) == len(units) and len({unit.kind for unit in known}) == 1
    if not is_right or not all(one.size > two.size for one, two in pairwise(known)):
        return None
    numbers = [float(number) for number, _ in _PART.findall(found["parts"])]
    total = sum(number * unit.size for number, unit in zip(numbers, known, strict=True))
    return Whole((-total if found["minus"] else total) / known[0].size, known[0])


def _read_clock(cell: str) -> Whole | None:
    found = _CLOCK.fullmatch(cell)
    if not found:
        return None
    whole = int(found["whole"])
    if found["half"]:
        if not 0 < whole <= _HOURS_OF_HALF_A_DAY:
            return None
        whole %= _HOURS_OF_HALF_A_DAY
        whole += _HOURS_OF_HALF_A_DAY if found["half"] in "Pp" else 0
    number = whole + int(found["minutes"]) / 60 + float(found["seconds"] or 0) / 3600
    return Whole(-number if found["minus"] else number)
