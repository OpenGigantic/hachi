"""Find the lines above the names of the columns, such as a title or the number of an account.

Programs write them into the files that they export, and people into the first rows of a sheet.
They are no names, and no rows of the table either.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._amounts import is_missing

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    _Row = tuple[int, list[str]]  # With its place in the file.

_SEPARATOR_LINE = re.compile(r"\ufeff?sep=(.?)\s*", re.IGNORECASE)  # For Excel.
_YEAR = re.compile(r"(?:19|20)[0-9]{2}")
ROWS_TO_LOOK_AT = 60
_MOST_LINES_ABOVE = 25
_LEAST_ROWS_BELOW = 2
_LONGEST_LINE = 60


def find_given_separator(head: str) -> str:
    """Return the separator that the first line names, as in ``sep=;``, or an empty text."""
    found = _SEPARATOR_LINE.fullmatch(head.partition("\n")[0])
    return found[1] if found else ""


def show_lines(lines: Sequence[str]) -> str:
    """Return the first line, and how many more there are.

    Args:
        lines: The lines above the names.
    """
    first = " ".join(lines[0].split())
    shown = first if len(first) <= _LONGEST_LINE else f"{first[:_LONGEST_LINE]}…"
    more = f" and {len(lines) - 1} more above the names" if len(lines) > 1 else ""
    return f"{shown!r}{more}"


def count_lines_above(
    rows: Sequence[Sequence[str]], looks_like_a_value: Callable[[str], bool]
) -> int:
    """Return how many of the rows that aren't empty are above the names of the columns.

    That is 0 unless the names are clear: the first row with more cells than each one above it,
    without a value in it, and with values below it. Most of the rows below are wider than those
    above, too. Otherwise, it's one odd row in a table without names. A heading over several
    columns, and names for only some of them, stay as they are.

    Args:
        rows: The first rows of a table. The empty ones tell where a new part begins.
        looks_like_a_value: Whether a cell is a number, an amount, or a date.
    """
    filled = [
        (place, [cell.strip() for cell in cells])
        for place, cells in enumerate(rows[:ROWS_TO_LOOK_AT])
        if any(cell.strip() for cell in cells)
    ]
    least = int(bool(filled) and _SEPARATOR_LINE.fullmatch(filled[0][1][0]) is not None)
    widths = [_count_cells(cells) for _, cells in filled]
    for number, (place, cells) in enumerate(filled[: _MOST_LINES_ABOVE + 1]):
        most_above = max(widths[:number], default=1)
        if widths[number] <= most_above or widths[number] < max(widths[number + 1 :], default=0):
            continue
        if number and not _are_wider(filled[number + 1 :], filled[:number]):
            return least
        below = [row for _, row in filled[number + 1 :]]
        is_heading = _are_names(cells, looks_like_a_value) and _has_values_below(
            cells, below, looks_like_a_value
        )
        above = filled[least:number]
        has_a_gap = bool(above) and above[-1][0] + 1 < place
        are_above = has_a_gap or all(_is_a_note(row, looks_like_a_value) for _, row in above)
        return number if is_heading and are_above else least
    return least


def _are_wider(rows: Sequence[_Row], others: Sequence[_Row]) -> bool:
    """Return whether most rows have more cells than each of the others.

    An empty cell at the end of ``Coffee,4.50,`` counts if the others don't have as many of them.
    """
    most = max(_count_cells(cells) for _, cells in others)
    most_with_empty = max(len(cells) for _, cells in others)
    wider = [_count_cells(cells) > most or len(cells) > most_with_empty for _, cells in rows]
    return sum(wider) * 2 > len(wider)


def _count_cells(cells: Sequence[str]) -> int:
    """Return the number of cells up to the last one that isn't empty."""
    return max((number for number, cell in enumerate(cells, 1) if cell), default=0)


def _are_names(cells: Sequence[str], looks_like_a_value: Callable[[str], bool]) -> bool:
    """Return whether each cell can be the name of a column. The first one can be empty."""
    return all(cells[1 : _count_cells(cells)]) and not _has_a_value(cells, looks_like_a_value)


def _has_a_value(cells: Sequence[str], looks_like_a_value: Callable[[str], bool]) -> bool:
    """Return whether a cell can't be a name. A year can be one."""
    given = [cell for cell in cells if cell and not _YEAR.fullmatch(cell)]
    return any(
        is_missing(cell) or not cell.strip("?") or looks_like_a_value(cell) for cell in given
    )


def _has_values_below(
    names: Sequence[str],
    rows: Sequence[Sequence[str]],
    looks_like_a_value: Callable[[str], bool],
) -> bool:
    """Return whether a column has values in most of its cells."""
    if len(rows) < _LEAST_ROWS_BELOW:
        return False
    for column in range(_count_cells(names)):
        cells = [row[column] for row in rows if column < len(row) and row[column]]
        values = sum(map(looks_like_a_value, cells))
        if values >= _LEAST_ROWS_BELOW and values * 2 > len(cells):
            return True
    return False


def _is_a_note(cells: Sequence[str], looks_like_a_value: Callable[[str], bool]) -> bool:
    """Return whether a row is a title, a comment, or a label with its value."""
    is_marked = cells[0].endswith(":") or cells[0].startswith("#")
    return is_marked or _count_cells(cells) == 1 or _has_a_value(cells, looks_like_a_value)
