"""Read amounts that have more than one number: ``9:30``, ``2:15 PM``, and ``1h 30min``."""

from __future__ import annotations

import re
from functools import lru_cache
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

from hachi.tools._dotted_numbers import names_only_a_product
from hachi.tools._units import find_unit

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.tools._file_table import Column
    from hachi.tools._units import Unit

_CLOCK = re.compile(
    r"(?P<minus>[-\u2212]?)(?P<whole>[0-9]{1,3}):(?P<minutes>[0-5][0-9])"
    r"(?::(?P<seconds>[0-5][0-9](?:\.[0-9]{1,6})?))?(?:\s?(?P<half>[AaPp])\.?[Mm]\.?)?"
    r"(?:\s?(?:min)?\s?/\s?(?:km|mi|mile))?"  # In a race, that is how fast somebody was.
    r"(?P<word>\s?(?i:uhr|hrs|hs|h|wib|wita|wit))?"
)
_NAMES_A_CLOCK = re.compile(  # What makes 7.30 a time, and not a number.
    r"(?P<hour>[0-9]{1,2})(?:(?:\.(?P<minutes>[0-5][0-9]))?(?P<word>\s?(?:uhr|wib|wita|wit))"
    r"|\.(?P<past>[0-5][0-9])(?P<half>\s?[ap]\.?m\.?))",
    re.IGNORECASE,
)
_HAS_A_POINT = re.compile(r"([0-9]{1,3})(?:\.([0-5][0-9]))?(?:\s?(?:h|hrs|hs))?", re.IGNORECASE)
_HOURS_WITH_MINUTES = re.compile(r"([-\u2212]?)([0-9]{1,3})\s?[hH]\s?([0-5][0-9])")  # 8h30
_PART = re.compile(r"([0-9]{1,9}(?:\.[0-9]{1,6})?)\s?([^\W\d_]+)")
_PARTS = re.compile(rf"(?P<minus>[-\u2212]?)(?P<parts>{_PART.pattern}(?:,?\s?{_PART.pattern})+)")
_RATIO = re.compile(r"[0-9]+:[0-9]+")
_HOURS_OF_HALF_A_DAY = 12
_PARTS_OF_AN_HOUR = frozenset({"00", "25", "50", "75"})
HOURS_FIRST = "h:mm"
MINUTES_FIRST = "m:ss"
_TAKES_PARTS = re.compile(r"\bsplit_part\s*\(\s*([^(),]+?)\s*,\s*':'", re.IGNORECASE)
# What a question that sees to the third part has, such as CASE WHEN d LIKE '%:%:%'.
_LOOKS_AT_THE_FORM = re.compile(
    r"\b(?:case|iif|like|glob|length|instr|replace)\b|':'\s*,\s*-?3", re.IGNORECASE
)
_OTHER_PARTS = (
    "Some times in {name} have three parts, and the first part of 1:02:45 isn't the same as that "
    "of {cell!r}. Use {advice}."
)


class Whole(NamedTuple):
    """An amount as one number.

    Attributes:
        number: The number, such as 1.5 for ``1h 30min``.
        unit: The unit of the first part, or None for a time with a colon.
        is_open: Whether it is one such as ``9:30``, which can be hours or minutes. 9.5 is right
            for both, as long as nothing in the column tells them apart.
    """

    number: float
    unit: Unit | None = None
    is_open: bool = False


def is_ratio(cell: str) -> bool:
    """Return whether a cell is like ``16:9``, which is no time."""
    return bool(_RATIO.fullmatch(cell)) and read_whole(cell) is None


def convert_clock(cell: str, form: str) -> float | None:
    """Return the number in a time with a colon, or None if the cell is something else.

    Args:
        cell: The text.
        form: ``h:mm`` for the hours in it, or ``m:ss`` for the minutes. It only says what a time
            with two parts means, because ``1:02:45`` always begins with the hours.
    """
    text = cell.strip()
    if pointed := _HAS_A_POINT.fullmatch(text):
        text = f"{pointed[1]}:{pointed[2] or '00'}"
    whole = read_whole(text)
    if whole is None or whole.unit:
        return None
    return whole.number * (1 if whole.is_open or form == HOURS_FIRST else 60)


def seems_a_clock(number: str) -> bool:
    """Return whether a number beside times, such as ``10.15``, is more likely one of them.

    With 7.5 or 7.50, hours can be meant.
    """
    minutes = number.partition(".")[2]
    is_minutes = len(minutes) == len("30") and minutes < "60"
    return is_minutes and minutes not in _PARTS_OF_AN_HOUR


def loses_gaps(column: Column) -> bool:
    """Return whether a cell such as ``n/a`` is empty in the table.

    It is among numbers and amounts, and among the versions of a product, which look like numbers.
    ``1:30`` beside ``45 min`` is an amount, too, and only a text because nothing tells whether it
    begins with hours.
    """
    is_unclear = column.has_unlike_amounts and column.writing.has_unclear_times
    is_product = column.is_code and names_only_a_product(column.name)
    return column.is_number or column.is_amount or is_unclear or is_product


def describe_clock(name: str, cell: str) -> str:
    """Return how a question gets the numbers of times with a colon.

    Args:
        name: The column, as a question has to write it.
        cell: One of its times, such as ``59:12``.
    """
    return (
        f"to_number({name}, '{HOURS_FIRST}') to get hours if {cell!r} begins with hours, "
        f"or to_number({name}, '{MINUTES_FIRST}') to get minutes if it begins with minutes"
    )


def find_cut_clock(sql: str, columns: Iterable[Column]) -> str:
    """Return what to change if a question takes ``59:12`` and ``1:02:45`` apart in the same way.

    Args:
        sql: The question.
        columns: The columns of the tables that it reads.
    """
    if _LOOKS_AT_THE_FORM.search(sql):
        return ""
    writings = {column.name.lower(): column.writing for column in columns}
    open_clocks = {name: each.open_clock for name, each in writings.items() if each.mixes_clocks}
    for found in _TAKES_PARTS.finditer(sql):
        name = found[1].rpartition(".")[2].strip('"`[]').lower()
        if cell := open_clocks.get(name):
            advice = describe_clock(found[1], cell)
            return _OTHER_PARTS.format(name=found[1], cell=cell, advice=advice)
    return ""


@lru_cache(maxsize=10_000)
def read_whole(cell: str) -> Whole | None:
    """Return the number in an amount with several parts, or None if the cell is something else.

    Args:
        cell: The text, without spaces around it.
    """
    if ":" in cell:
        return _read_clock(cell)
    if clock := _NAMES_A_CLOCK.fullmatch(cell):
        minutes, word = clock["minutes"] or clock["past"] or "00", clock["word"] or clock["half"]
        return _read_clock(f"{clock['hour']}:{minutes}{word}")
    if hours := _HOURS_WITH_MINUTES.fullmatch(cell):
        number = (int(hours[2]) * 60 + int(hours[3])) / 60
        return Whole(-number if hours[1] else number, find_unit("h"))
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
    minutes = whole * 60 + int(found["minutes"])  # So that 1:55 is the same as 115 / 60.
    number = (minutes * 60 + float(found["seconds"] or 0)) / 3600
    is_open = not (found["seconds"] or found["half"] or found["word"])
    return Whole(-number if found["minus"] else number, is_open=is_open)
