"""Find questions that take ``7.30`` for a number of hours.

A file with ``7.30`` below ``Beginn`` mostly means half past seven. To sort or to compare such
times, their numbers are right. For the hours between two of them, they aren't, and nothing tells
for certain whether ``7.30`` is a time, a price, or 7.3 hours. So the question has to say it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._column_uses import find_meanings
from hachi.tools._file_table import show_name

if TYPE_CHECKING:
    from hachi.tools._table_questions import Finding

_IS_A_TIME = (
    "{name} seems to have times: {cell!r} is {hours} hours, and not {number}. Use "
    "to_number({name}, 'h:mm') for the hours, also for each other column of times, or "
    "to_number({name}, '.') if they are prices or other numbers."
)
_IS_IN_HOURS = (
    "to_number gives hours for the times in {name}, so {time} is {hours} there. Write {hours}, or "
    "'{time} Uhr' in quotes beside the column."
)
_PARTS_OF_AN_HOUR = frozenset((0, 25, 50, 75))  # 7.50 can be meant in hours.
_SAYS_WHICH = re.compile(r"\bto_number\s*\([^()]+,\s*'(?:h:mm|\.)'", re.IGNORECASE)
_IN_PARTS = r"\b(?:replace|split_part|substr|substring|instr|printf|format)\s*\(\s*"
_NUMBER = r"(?P<hour>[0-9]{1,2})\.(?P<minute>[0-5][0-9])(?![\w.])"


def find_clock_as_number(finding: Finding) -> str:
    """Return what to change if a question calculates with times as if they were numbers."""
    columns = [each for table in finding.used_tables for each in table.columns]
    clocks = [column for column in columns if column.has_pointed_clocks]
    meanings = find_meanings(finding, clocks) if clocks else {}
    for column in clocks:
        key = column.name.lower()
        given = {key} if _SAYS_WHICH.search(finding.sql) else {key, *meanings}
        names = "|".join(write_pattern(name) for name in given if key in meanings.get(name, ()))
        name = rf"(?:{names})(?![\"`\]]?\s*,)"  # In front of a comma, it says which.
        value = rf"(?:\b(?:to_number|cast)\s*\(\s*)?{name}(?:\s+as\s+\w+)?\s*\)?"
        uses = (
            rf"\b(?:sum|avg|total)\s*\(\s*(?:distinct\s+)?{value}",
            rf"{value}\s*(?:-(?!-)|[+*/])",
            rf"(?<!-)[-+*/]\s*{value}",
            rf"{_IN_PARTS}(?:{names})",
        )
        if any(re.search(use, finding.sql, re.IGNORECASE) for use in uses):
            cell = column.clocks.example
            hour, minute = map(int, re.findall(r"[0-9]+", cell)[:2])
            return _IS_A_TIME.format(
                name=show_name(column.name),
                cell=cell,
                hours=f"{hour + minute / 60:.4g}",
                number=f"{hour}.{minute:02}",
            )
    return ""


def find_time_without_quotes(finding: Finding) -> str:
    """Return what to change in ``beginn > 7.30`` if ``7.30 Uhr`` counts as 7.5 hours."""
    columns = [each for table in finding.used_tables for each in table.columns]
    for column in columns:
        if not (column.clocks.has_word and "." in column.clocks.signs):
            continue
        value = rf"(?:to_number\s*\(\s*)?{write_pattern(column.name)}\s*\)?"
        compares = rf"{value}\s*(?:[<>=!]+|(?:not\s+)?between|in\s*\()\s*{_NUMBER}"
        found = re.search(compares, finding.sql, re.IGNORECASE)
        if found and int(found["minute"]) not in _PARTS_OF_AN_HOUR:
            hours = f"{int(found['hour']) + int(found['minute']) / 60:.6g}"
            time = f"{found['hour']}.{found['minute']}"
            return _IS_IN_HOURS.format(name=show_name(column.name), time=time, hours=hours)
    return ""
