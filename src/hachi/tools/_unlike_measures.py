"""Find questions that ask for the largest one of amounts such as ``2 kg``, ``3 l``, and ``10 kg``.

Such a column is a text for SQLite, because ``3 m`` and ``20 ms`` can also be names. So it goes
letter by letter, and ``10 kg`` is below ``2 kg``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.tools._column_uses import find_meanings
from hachi.tools._file_table import show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import IS_RANDOM, changes_the_answer
from hachi.tools._select_items import WORD, unquote
from hachi.tools._sorted_places import find_sorted_places, write_orders

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterable

    from hachi.tools._file_table import Column
    from hachi.tools._sorted_places import Place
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
    if IS_RANDOM.search(finding.sql):
        return ""
    columns = [column for table in finding.used_tables for column in table.columns]
    for column in (column for column in columns if column.mixes_measures):
        places = _find_places(finding, column)
        if places and (mistake := _find_mistake(db, finding, column, places, limit)):
            return mistake
    return ""


def _find_places(finding: Finding, column: Column) -> list[Place]:
    """Return where a question sorts or compares a column alone, also under another name."""
    meanings, found = find_meanings(finding, [column]), []
    for place in find_sorted_places(finding.sql):
        words = WORD.findall(finding.sql[slice(*place)])
        is_a_name = len(words) == 1 or words[1:-1] == ["."]
        if is_a_name and meanings.get(unquote(words[-1]).lower()):
            found.append(place)
    return found


def _find_mistake(
    db: sqlite3.Connection,
    finding: Finding,
    column: Column,
    places: Iterable[Place],
    limit: Callable[[], object],
) -> str:
    sql, amounts = finding.sql, finding.amounts
    limit()
    before, amounts.mistake = amounts.mistake, ""
    try:
        is_wrong = changes_the_answer(db, sql, write_orders(sql, dict.fromkeys(places, "amount")))
        compares_units = bool(amounts.mistake)
    finally:
        amounts.mistake = before
    # WHERE unit_of(amount) = 'kg' leaves out the liters, also if they are compared before that.
    if compares_units and not any(each.function == "unit_of" for each in read_quoted_texts(sql)):
        finding.remarks.append(_describe(_CANT_BE_COMPARED, column))
        return ""
    return _describe(_NEEDS_NUMBERS, column) if is_wrong else ""


def _describe(text: str, column: Column) -> str:
    units = column.writing.known_units
    names = " and ".join(sorted(unit.name for unit in units))
    return text.format(name=show_name(column.name), units=names, unit=units[0].name)
