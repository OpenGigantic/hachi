"""Find questions that multiply by a percentage as if ``20%`` were 0.2.

``to_number('20%')`` is 20, so that the numbers are those in the file. ``net * to_number(tax)`` is
then 100 times too large, and ``1 - to_number(discount)`` is below zero.
"""

from __future__ import annotations

import re
import sqlite3
from typing import TYPE_CHECKING

from hachi.tools._column_uses import find_meanings
from hachi.tools._file_table import show_name
from hachi.tools._operands import Operation, find_operations, put_around
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows
from hachi.tools._select_items import unquote

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from hachi.tools._amounts import AmountReader, Value
    from hachi.tools._file_table import Column
    from hachi.tools._table_questions import Finding

_IS_A_FACTOR = (
    "{cell!r} is {number:.15g} here and not {share:.6g}, so {text} is too large as a factor. Write "
    "{better}."
)
_IS_ONE = re.compile(r"1(?:\.0*)?")
_IS_A_NUMBER = re.compile(r"[-+]?[0-9.]+(?:e[-+]?[0-9]+)?", re.IGNORECASE)
_HAS_A_HUNDRED = re.compile(r"(?<![\w.])(?:10{2,}(?:\.0*)?|0?\.0+1|1e-?[2-9])(?![\w.])", re.I)
_IN_QUOTES = re.compile(r"'(?:[^']|'')*'")
_READS_A_SHARE = re.compile(
    r"\s*(?:to_number|sum|avg|min|max|round|coalesce|ifnull)\s*\((.*)\)\s*", re.IGNORECASE | re.S
)
_NAME = re.compile(r"\s*(?:[\w$]+\s*\.\s*)?([\w$]+|\"[^\"]+\"|`[^`]+`|\[[^\]]+\])\s*(?:,.*)?", re.S)


def find_percent_as_a_factor(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a question multiplies by a percentage without dividing by 100.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long the second answer can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    columns = [column for table in finding.used_tables for column in table.columns]
    shares = [column for column in columns if column.writing.smallest_share]
    if not shares or _HAS_A_HUNDRED.search(_IN_QUOTES.sub("''", sql)) or IS_RANDOM.search(sql):
        return ""
    meanings = find_meanings(finding, shares)
    operations = [*find_operations(sql)]
    factors = {part: each for each in operations for part in _find_factors(sql, each, meanings)}
    factors = {
        part: each for part, each in factors.items() if not _is_divided(sql, part, operations)
    }
    if not factors:
        return ""
    db.create_function("read_share", 2, _read_share(finding.amounts), deterministic=True)
    limit()
    try:
        rows = db.execute(sql)
        others = db.execute(put_around(sql, dict.fromkeys(factors, 100), "read_share"))
        if are_same(show_rows(rows), show_rows(others), is_ordered="order by" in sql.lower()):
            return ""
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise
        return ""  # Behind a UNION, an ORDER BY has to be the same as what it sorts.
    texts = dict.fromkeys(sql[slice(*part)] for part in sorted(factors))
    first = next(iter(texts))
    column = next(each for each in shares if each.name.lower() in meanings[_find_name(first)])
    cell = column.writing.smallest_share
    number = finding.amounts.find_number(cell) or 0.0
    advice = (f"{_write_number(text, shares)} / 100.0 in place of {text}" for text in texts)
    return _IS_A_FACTOR.format(
        cell=cell, number=number, share=number / 100, text=first, better=" and ".join(advice)
    )


def _write_number(text: str, columns: list[Column]) -> str:
    """Return a value as a number, also if the question has only the name of its column."""
    names = {column.name.lower(): column.name for column in columns}
    name = names.get(unquote(text).lower())
    return f"to_number({show_name(name)})" if name else text


def _read_share(amounts: AmountReader) -> Callable[[int, Value], Value]:
    """Return a function that divides a percentage, also if it is still a text."""

    def _divide(size: int, value: Value) -> Value:
        number = amounts.find_number(value) if isinstance(value, str) else value
        return number / size if isinstance(number, (int, float)) else value

    return _divide


def _find_factors(
    sql: str, operation: Operation, meanings: Mapping[str, frozenset[str]]
) -> Iterator[tuple[int, int]]:
    """Yield where a calculation has a percentage as a factor, or beside a 1."""
    left, right = operation.left, operation.right
    if operation.sign not in {"*", "+", "-"} or not left or not right:
        return
    for part, other in ((left, right), (right, left)):
        beside = sql[slice(*other)]
        is_share = bool(meanings.get(_find_name(sql[slice(*part)])))
        is_factor = operation.sign == "*" and not _IS_A_NUMBER.fullmatch(beside)
        is_rest = operation.sign != "*" and _IS_ONE.fullmatch(beside)
        if is_share and (is_factor or is_rest):
            yield part


def _find_name(text: str) -> str:
    """Return the column that a value is, also in ``to_number(...)``, or an empty text."""
    while inside := _READS_A_SHARE.fullmatch(text):
        text = inside[1]
    found = _NAME.fullmatch(text)
    return unquote(found[1]).lower() if found else ""


def _is_divided(sql: str, part: tuple[int, int], operations: list[Operation]) -> bool:
    """Return whether a percentage is a weight in a mean, as in ``SUM(a * b) / SUM(a)``."""
    return any(
        each.sign == "/"
        and each.left
        and each.left[0] <= part[0]
        and part[1] <= each.left[1]
        and not _IS_A_NUMBER.fullmatch(sql[slice(*(each.right or (0, 0)))])
        for each in operations
    )
