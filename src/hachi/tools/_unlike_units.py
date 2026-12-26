"""Find differences between two columns whose amounts have different units.

``to_number('1 kg')`` is 1 and ``to_number('900 g')`` is 900, so that the numbers are those in the
file. In one column, two units are noticed. Here, each column has one, and only what a question
makes of both is wrong.
"""

from __future__ import annotations

import sqlite3
from functools import partial
from typing import TYPE_CHECKING

from hachi.tools._compared_units import find_unlike_units
from hachi.tools._file_table import show_name
from hachi.tools._operands import put_around
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows
from hachi.tools._units import convert

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from hachi.tools._amounts import AmountReader, Value
    from hachi.tools._compared_units import Measured
    from hachi.tools._table_questions import Finding
    from hachi.tools._units import Unit

_NEEDS_ONE_UNIT = (
    "{first} and {second}, so their numbers can't be subtracted, added up, or compared. Use "
    "{advice}."
)
_NEEDS_A_RATE = (
    "{first} and {second}, which can't be subtracted, added up, or compared. Show each of them "
    "alone, or multiply one of them by a rate first."
)
_RATES = (1e-6, 1e6)  # If the answer is the same with both, no rate matters.


def find_mixed_units(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a question subtracts grams from kilograms, or compares them.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long the second answer can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    ways: list[tuple[Unit, Unit, float]] = []  # From which unit to which, or by which rate.
    tries = []
    for values in find_unlike_units(finding) if not IS_RANDOM.search(sql) else ():
        units = list(dict.fromkeys(value.unit for value in values.values()))
        is_money = all(unit.is_money for unit in units)
        for rate in _RATES if is_money else (0,):
            places = {span: len(ways) + units.index(value.unit) for span, value in values.items()}
            tries.append((values, places, is_money))
            ways += [(unit, units[0], rate) for unit in units]
    if not tries:
        return ""
    write = partial(_write_in_one_unit, finding.amounts, ways)
    db.create_function("write_in_one_unit", 2, write, deterministic=True)
    limit()
    for values, places, is_money in tries:
        if _changes_the_answer(db, sql, put_around(sql, places, "write_in_one_unit")):
            return _explain(finding, values, is_money=is_money)
    return ""


def _write_in_one_unit(
    amounts: AmountReader, ways: Sequence[tuple[Unit, Unit, float]], way: int, value: Value
) -> Value:
    """Return the number of an amount after one of some conversions."""
    number = amounts.find_number(value) if isinstance(value, str) else value
    if not isinstance(number, (int, float)):
        return value
    unit, wanted, rate = ways[way]
    if rate:
        return number if unit == wanted else number * rate
    return convert(number, unit, wanted)


def _changes_the_answer(db: sqlite3.Connection, sql: str, better: str) -> bool:
    try:
        rows = show_rows(db.execute(sql)), show_rows(db.execute(better))
        return not are_same(*rows, is_ordered="order by" in sql.lower())
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise
        return False  # Behind a UNION, an ORDER BY has to be the same as what it sorts.


def _explain(
    finding: Finding, values: Mapping[tuple[int, int], Measured], *, is_money: bool
) -> str:
    """Return what to change, with the first two values that have different units."""
    columns = {column.name: column for table in finding.used_tables for column in table.columns}
    texts: dict[str, Measured] = {}
    for span, value in values.items():
        name = show_name(value.column) if value.column else finding.sql[slice(*span)]
        texts.setdefault(name, value)
    wanted = next(value.unit for value in values.values() if value.column)
    has_one = all(value.unit == wanted for value in values.values() if value.column)
    advice = []
    for text, value in texts.items():
        if value.column and has_one and columns[value.column].writing.only_unit == wanted:
            advice.append(columns[value.column].advise())
        elif value.column:
            advice.append(f"to_number({text}, {wanted.name!r})")
        else:
            number = finding.amounts.find_number(text.strip("'"))
            better = f"{convert(number, value.unit, wanted):.15g}" if number else "a number"
            advice.append(f"{better} in place of {text}")
    first = next(iter(texts))
    unit = texts[first].unit
    second = next((text for text, value in texts.items() if value.unit != unit), first)
    other = next(value.unit for value in values.values() if value.unit != unit)
    return (_NEEDS_A_RATE if is_money else _NEEDS_ONE_UNIT).format(
        first=f"{first} is in {unit.name}",
        second=f"{second} in {other.name}",
        advice=", and ".join(advice) if has_one else " and ".join(advice),
    )
