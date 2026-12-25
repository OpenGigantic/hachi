"""Tell the functions of a question how each column writes its cells.

A function such as ``to_number`` gets a cell, and not the column that it comes from. In a table
with a distance of ``5 km`` and a climb of ``300 m``, a plain 15 is 15 km or 15 m, so the columns
that the question gives to ``to_number`` have to tell which of the two it is.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._file_table import read_cells
from hachi.tools._select_items import asks_for_all_columns, read_new_names
from hachi.tools._units import find_unit

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from hachi.tools._amounts import AmountReader
    from hachi.tools._dates import DateReader
    from hachi.tools._file_table import Table
    from hachi.tools._units import Unit

# In these, a name can stand for another column: WITH t(climb, distance) AS (SELECT * FROM data).
_GIVES_OTHER_NAMES = re.compile(
    r"\b(?:union|except|intersect)\b|\)\s*as\s*(?:(?:not\s+)?materialized\s*)?\(", re.IGNORECASE
)
_CALL = re.compile(r"\bto_number\s*\(\s*(?P<value>[^()',]*)", re.IGNORECASE)
_WAY = re.compile(r"\s*(?:\)|,\s*'(?P<unit>[^']*)')")


def note_cells(
    table: Table, sql: str, amounts: AmountReader, dates: DateReader
) -> Iterator[list[str | None]]:
    """Yield the cells of each row, and tell *amounts* and *dates* how each column writes them.

    Args:
        table: The table.
        sql: The question.
        amounts: Gets the units and the sign before the decimals.
        dates: Gets the order of the days and the months.
    """
    dated = [(n, column) for n, column in enumerate(table.columns) if column.is_date]
    places = [(n, column) for n, column in enumerate(table.columns) if column.amount]
    asked = [(n, column) for n, column in places if _is_asked(column.name, sql)]
    timed = {
        n
        for n, column in asked
        if (column.writing.has_times or column.writing.has_other_times)
        and not column.has_pointed_clocks
    }
    clocks = {n for n, column in asked if column.writing.has_times}
    units = {n: column.writing.only_unit for n, column in asked if column.writing.has_plain}
    for row in read_cells(table):
        for place, column in places:
            if (cell := row[place]) and place in timed:
                amounts.learn_time(cell, column.writing)
            if cell and place in clocks and ":" in cell:
                amounts.learn_clock(cell, column.writing)
            if cell:
                amounts.learn(cell, column.decimal)
                if place in units:
                    amounts.learn_plain(cell, units[place])
        for place, column in dated:
            if (cell := row[place]) and column.dates.has_open_dates:
                dates.learn(cell, column.dates)
        yield row


def find_asked_units(sql: str, tables: Sequence[Table]) -> Mapping[Unit, frozenset[Unit | None]]:
    """Return the units of the columns that a question turns into each unit.

    In ``to_number(distance, 'km')``, a 15 is what it is in the distances. Nothing is returned if
    the question also turns something else than a column of the files into a number.

    Args:
        sql: The question.
        tables: The tables.
    """
    if _GIVES_OTHER_NAMES.search(sql):
        return {}
    new_names = read_new_names(sql)
    columns = [
        column
        for table in tables
        for column in table.columns
        if column.name.lower() not in new_names
    ]
    found: dict[Unit, set[Unit | None]] = {}
    for call in _CALL.finditer(sql):
        way, value = _WAY.match(sql, call.end()), call["value"].strip()
        asked = [each for each in columns if re.fullmatch(write_pattern(each.name), value)]
        if not way or not asked:
            return {}
        if unit := find_unit(way["unit"] or ""):
            found.setdefault(unit, set()).update(each.writing.only_unit for each in asked)
    return {unit: frozenset(units) for unit, units in found.items()}


def _is_asked(name: str, sql: str) -> bool:
    return asks_for_all_columns(sql) or bool(re.search(write_pattern(name), sql))
