"""Find questions that ask for the largest one of amounts such as ``2 kg``, ``3 l``, and ``10 kg``.

Such a column is a text for SQLite, because ``3 m`` and ``20 ms`` can also be names. So it goes
letter by letter, and ``10 kg`` is below ``2 kg``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._column_uses import find_meanings
from hachi.tools._file_table import show_name
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows
from hachi.tools._select_items import WORD, unquote
from hachi.tools._sorted_places import find_sorted_places, write_orders

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Mapping

    from hachi.tools._file_table import Column
    from hachi.tools._table_questions import Finding

_NEEDS_NUMBERS = (
    "{name} has amounts in {units}, so SQLite compares it letter by letter, and that changes the "
    "answer here. Use to_number({name}) instead of {name} there."
)
_CANT_BE_COMPARED = (
    "{name} has amounts in {units}, which can't be compared, so they were compared letter by "
    "letter. Ask for one unit at a time, with GROUP BY unit_of({name}) or WHERE unit_of({name}) = "
    "{unit!r}."
)
_IS_A_NAME = re.compile(r"(?:[\w$]+\s*\.\s*)?(?:[\w$]+|\"[^\"]+\"|`[^`]+`|\[[^\]]+\])")


def find_sizes_by_letter(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if the letters of some amounts give another answer than their sizes.

    If a question compares amounts whose units have nothing to do with each other, no answer is
    right. Then this adds a remark to those of the question.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long the second answer can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql, amounts = finding.sql, finding.amounts
    columns = [column for table in finding.used_tables for column in table.columns]
    columns = [column for column in columns if column.mixes_measures]
    meanings = find_meanings(finding, columns) if columns else {}
    asked = {
        place: name
        for place in find_sorted_places(sql)
        if (name := _find_column(sql[place.start : place.end], meanings))
    }
    if not asked or IS_RANDOM.search(sql):
        return ""
    limit()
    before, amounts.mistake = amounts.mistake, ""
    by_letter = [*show_rows(db.execute(sql))]
    by_size = [*show_rows(db.execute(write_orders(sql, dict.fromkeys(asked, "amount"))))]
    compares_units, amounts.mistake = bool(amounts.mistake), before
    name = next(iter(asked.values()))
    column = next(column for column in columns if column.name.lower() == name)
    if compares_units:
        finding.remarks.append(_describe(_CANT_BE_COMPARED, column))
        return ""
    is_ordered = "order by" in sql.lower()
    is_same = are_same(iter(by_letter), iter(by_size), is_ordered=is_ordered)
    return "" if is_same else _describe(_NEEDS_NUMBERS, column)


def _find_column(text: str, meanings: Mapping[str, frozenset[str]]) -> str:
    """Return the column that a term is, also by another name, or an empty text."""
    if not _IS_A_NAME.fullmatch(text):
        return ""
    return min(meanings.get(unquote(WORD.findall(text)[-1]).lower(), ()), default="")


def _describe(text: str, column: Column) -> str:
    units = column.writing.known_units
    names = " and ".join(sorted(unit.name for unit in units))
    return text.format(name=show_name(column.name), units=names, unit=units[0].name)
