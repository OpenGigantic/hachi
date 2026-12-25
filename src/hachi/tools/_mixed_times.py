"""Find the numbers beside times that have another unit: ``45`` and ``0:45``.

In a time sheet, both are a break of 45 minutes. In a list of laps, both are 45 seconds. As
numbers they are 45 and 0.75, so nobody can add them up before the question says what they are.
"""

from __future__ import annotations

import re
from statistics import median
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._amounts import NUMBER, find_unit_of, read_both_ways
from hachi.tools._parts_of_amounts import HOURS_FIRST, MINUTES_FIRST, read_whole
from hachi.tools._units import HOUR

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.tools._file_table import Table

_PAST = re.compile(r"\.[0-5][0-9]$")  # In 7.45, but not in 7.5 and 7.75.
_IN_HOURS = re.compile(r"[0-9]+\.[0-9]+")  # Of 0.75 h.
_TIMES_AS_LARGE = 6  # Between 1, for 8 beside 7:30, and 60, for 45 beside 0:45.


class UnlikeNumber(NamedTuple):
    """A number that has another unit than the times in its column.

    Attributes:
        number: The largest one, such as ``45``.
        time: One of the times, such as ``0:45`` and ``7h 50min``.
    """

    number: str
    time: str

    def describe(self, name: str) -> str:
        """Return how a question gets numbers in one unit from such a column.

        Args:
            name: The column, as a question has to write it.
        """
        number, time = map(repr, self)
        hours = f"to_number({name}, '{HOURS_FIRST}', 'min') to get hours if "
        in_hours = f"{number} is in minutes (or 'h' if it is in hours)"
        whole = read_whole(self.time)
        if whole is None or not whole.is_open:
            return hours + in_hours
        return (
            f"{hours}{time} begins with hours and {in_hours}, or to_number({name}, "
            f"'{MINUTES_FIRST}', 's') to get minutes if {time} begins with minutes and {number} "
            "is in seconds"
        )


def look_at_numbers(table: Table) -> None:
    """Note what the plain numbers in each column of times are.

    Args:
        table: The table, whose columns have counted their cells.
    """
    for place, column in enumerate(table.columns):
        if column.numbers and column.writing.has_times:
            cells = [row.cells[place].strip() for row in table.rows()]
            numbers = [cell for cell in cells if NUMBER.fullmatch(cell)]
            column.writing.unlike = _find_unlike_number(cells, numbers)
            column.writing.has_decimal_hours = _have_decimal_hours(numbers)
        if column.writing.units[HOUR] and not column.writing.has_decimal_hours:
            cells = [row.cells[place].strip() for row in table.rows()]
            hours = [_IN_HOURS.match(cell) for cell in cells if find_unit_of(cell) == HOUR]
            column.writing.has_decimal_hours = _have_decimal_hours(
                each[0] for each in hours if each
            )


def _find_unlike_number(cells: Iterable[str], numbers: Iterable[str]) -> UnlikeNumber | None:
    """Return one of the numbers if they are far too large to be hours like the times.

    Args:
        cells: The cells of the column, some of which are times such as ``0:45``.
        numbers: Its plain numbers.
    """
    times = {cell: hours for cell in cells if (hours := _find_hours(cell))}
    sizes = {number: abs(float(number)) for number in numbers}
    given = [size for size in sizes.values() if size]
    if not times or not given:
        return None
    ratios = (measure(given) / measure(times.values()) for measure in (median, max))
    if max(ratios) < _TIMES_AS_LARGE:
        return None
    is_open = {cell: whole.is_open for cell in times if (whole := read_whole(cell))}
    time = max(times, key=lambda cell: is_open.get(cell, False))
    return UnlikeNumber(max(sizes, key=lambda number: sizes[number]), time)


def _have_decimal_hours(numbers: Iterable[str]) -> bool:
    """Return whether one of the numbers beside times can't be a time, such as 7.5 and 7.75."""
    return any("." in number and not _PAST.search(number) for number in numbers)


def _find_hours(cell: str) -> float:
    """Return the number that a time has if it counts in hours, or 0 for other cells."""
    whole = read_whole(cell)
    if whole and whole.unit in (None, HOUR):
        return abs(whole.number)
    if whole or find_unit_of(cell) != HOUR:
        return 0
    return abs(read_both_ways(cell)[0] or 0)
