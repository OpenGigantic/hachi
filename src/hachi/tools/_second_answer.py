"""Answer a question a second time, with numbers in place of the amounts.

A column of amounts is compared by its numbers. SQLite forgets that where a value goes through a
calculation or another SELECT, or is on the right of a comparison, and then it goes letter by
letter. No list of such places is complete. So the question also runs on tables that hold the
numbers themselves. If both answers are the same, SQLite has compared the numbers.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from functools import partial
from itertools import zip_longest
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import asks_for_words, write_pattern
from hachi.tools._amounts import is_amount
from hachi.tools._file_table import quote
from hachi.tools._select_items import WORD, read_new_names

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from collections.abc import Set as AbstractSet

    from hachi.tools._amounts import AmountReader, Value
    from hachi.tools._file_table import Column, Table
    from hachi.tools._table_questions import Finding

_LOST = (
    "SQLite compares amounts letter by letter behind a function, a calculation, or another "
    "SELECT, and that changes the answer here. Use {advice}, instead of the column alone, also in "
    "an inner SELECT."
)
_NO_NAMES = " NATURAL JOIN and USING can't do that, so compare the columns with ON."
_JOINS_BY_NAME = re.compile(r"\b(?:natural|using)\b", re.IGNORECASE)
_COMPARES_ALL = re.compile(
    r"\b(?:natural|using|distinct|union|except|intersect)\b|\(\s*select\s+(?:\w+\s*\.\s*)?\*",
    re.IGNORECASE,
)
_IS_ORDERED = re.compile(r"\border\s+by\b", re.IGNORECASE)
# What these give for an amount is the same for its number. Any other function gets the text.
_KEEPS_THE_VALUE = frozenset(
    {"", "sum", "avg", "total", "min", "max", "count", "abs", "round", "to_number", "cast"}
    | {"ceil", "ceiling", "floor", "trunc", "mod", "sign", "sqrt", "pow", "power"}
    | {"coalesce", "ifnull", "nullif", "iif", "lag", "lead", "nth_value"}
    | {"first_value", "last_value"}
)
_KEYWORDS_BEFORE_A_BRACKET = frozenset(
    {"select", "by", "where", "and", "or", "on", "having", "when", "then", "else", "case", "in"}
    | {"between", "not", "from", "join", "as", "over", "with", "distinct", "all", "using"}
    | {"filter", "values", "exists", "union", "except", "intersect", "limit", "offset", "is"}
)
_LOOKS_AT_THE_TEXT = frozenset({"like", "glob", "regexp", "match", "|"})
_BETWEEN_VALUES = frozenset({"not", "in", "between", "and", "is", "distinct", "from"})
_TO_A_TEXT = frozenset({"text", "varchar", "char", "nvarchar", "clob", "blob"})
_NAMES_A_UNIT = re.compile(r"\bunit_of\s*\(|\bto_number\s*\([^()]*,\s*'[^.,']", re.IGNORECASE)
_MOST_COLUMNS_NAMED = 3


def find_lost_values(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if the numbers in the amounts give another answer than their texts.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables with the numbers.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    columns = _find_number_columns(finding)
    if not columns:
        return ""
    words: set[str] = set()
    for table in finding.tables:
        words |= _copy(db, other, table, columns, finding.amounts)
    if len(words) > 1 and _keeps_words_apart(finding.sql, columns):
        return ""
    for name in finding.line_tables:
        other.execute(f"CREATE TABLE {quote(name)} (number INTEGER PRIMARY KEY, text TEXT)")
    for name in finding.used_line_tables:
        rows = db.execute(f"SELECT * FROM {quote(name)}")  # noqa: S608 (quoted)
        other.executemany(f"INSERT INTO {quote(name)} VALUES (?, ?)", rows)  # noqa: S608 (quoted)
    for (view,) in db.execute("SELECT sql FROM sqlite_master WHERE type = 'view'").fetchall():
        other.execute(view)
    limit()
    names = {column.name.lower() for column in columns}
    sql = _write_numbers(finding.sql, _find_meanings(finding.sql, names), finding.amounts)
    rows, others = db.execute(finding.sql), other.execute(sql)
    is_ordered = bool(_IS_ORDERED.search(sql))
    show = partial(_show_row, amounts=finding.amounts, words=words)
    if _are_same(map(show, rows), map(show, others), is_ordered=is_ordered):
        return ""
    advice = " and ".join(dict.fromkeys(column.advise() for column in columns))
    return _LOST.format(advice=advice) + (_NO_NAMES if _JOINS_BY_NAME.search(sql) else "")


def _find_number_columns(finding: Finding) -> list[Column]:
    """Return the columns of amounts that the question may compare, and whose text it ignores."""
    is_open = bool(_COMPARES_ALL.search(finding.sql))
    tables = finding.tables if is_open else finding.used_tables  # NATURAL JOIN isn't noted there.
    amounts = [column for table in tables for column in table.columns]
    amounts = [
        column
        for column in amounts
        if column.is_amount or (column.has_words and not asks_for_words(finding.sql, column.name))
    ]
    if _NAMES_A_UNIT.search(finding.sql):
        amounts = [column for column in amounts if not column.writing.known_units]
    amounts = [column for column in amounts if len(column.writing.known_units) < 2]  # noqa: PLR2004
    meanings = _find_meanings(finding.sql, {column.name.lower() for column in amounts})
    read, as_texts = _find_uses(finding.sql, meanings)
    return [
        column
        for column in amounts
        if (is_open or column.name.lower() in read) and column.name.lower() not in as_texts
    ]


def _find_meanings(sql: str, names: AbstractSet[str]) -> dict[str, frozenset[str]]:
    """Return which columns of *names* are in each name of a question, in lower case."""
    meanings = {name: frozenset({name}) for name in names}
    for name, meaning in read_new_names(sql).items():
        inside = {meaning.column} if meaning.column else meaning.inside
        found = frozenset().union(*(meanings.get(word, frozenset()) for word in inside))
        if found:
            meanings[name] = meanings.get(name, frozenset()) | found
    return meanings


def _find_uses(
    sql: str, meanings: dict[str, frozenset[str]]
) -> tuple[AbstractSet[str], AbstractSet[str]]:
    """Return the columns that a question names, and those whose text it looks at."""
    read: set[str] = set()
    as_texts: set[str] = set()
    words = ["", *_read_words(sql), "", ""]
    functions = [""]
    for number, word in enumerate(words[1:-2], 1):
        before, after = words[number - 1], words[number + 1]
        if word == "(":
            is_name = before[:1].isalnum() and before not in _KEYWORDS_BEFORE_A_BRACKET
            functions.append("" if before in ("select", "from") else before if is_name else "")
        elif word == ")" and len(functions) > 1:
            functions.pop()
        elif columns := meanings.get(word.strip('"`[]'), frozenset()) if after != "(" else None:
            read |= columns
            is_text = not _KEEPS_THE_VALUE.issuperset(functions)
            is_text = is_text or not _LOOKS_AT_THE_TEXT.isdisjoint((before, after))
            is_text = is_text or (after == "not" and words[number + 2] in _LOOKS_AT_THE_TEXT)
            is_text = is_text or (after == "as" and words[number + 2] in _TO_A_TEXT)
            as_texts |= columns if is_text else set()
    return read, as_texts


def _read_words(sql: str) -> Iterator[str]:
    return (word.lower() for word in WORD.findall(sql) if not word.startswith(("--", "/*")))


def _write_numbers(sql: str, meanings: dict[str, frozenset[str]], amounts: AmountReader) -> str:
    """Return the question with numbers for the texts that it compares with an amount.

    That is ``'1200'`` for ``'1,200.00'``, and what is below all numbers for the empty text.
    """
    parts, done, last, before = [], 0, "", ""
    for found in WORD.finditer(sql):
        word = found[0].lower()
        if word[0] == "'" and last in meanings:
            text = word.strip("'")
            number = amounts.find_number(text) if is_amount(text) else None
            number = -math.inf if not text and before in ("<", ">", "=") else number
            if number is not None:
                shown = "-9e999" if math.isinf(number) else f"'{number:.15g}'"
                parts += [sql[done : found.start()], shown]
                done = found.end()
        before = word
        if word[0] == "'":
            continue
        if (word[0].isalpha() or word[0] in '"`[_') and word not in _BETWEEN_VALUES:
            last = word.strip('"`[]')
    return "".join([*parts, sql[done:]])


def _keeps_words_apart(sql: str, columns: Sequence[Column]) -> bool:
    """Return whether a question lists different words, such as TBD and free, one by one."""
    names = "|".join(write_pattern(column.name) for column in columns if column.has_words)
    lists = rf"\b(?:group|partition)\s+by\b[^()]*(?:{names})"
    return bool(names) and bool(_COMPARES_ALL.search(sql) or re.search(lists, sql, re.IGNORECASE))


def _copy(
    db: sqlite3.Connection,
    other: sqlite3.Connection,
    table: Table,
    numbers: Sequence[Column],
    amounts: AmountReader,
) -> set[str]:
    """Copy a table to the other database, with numbers in some columns.

    Returns:
        The words in these columns that are no number. They are missing in the copy.
    """
    words: set[str] = set()

    def _read(cell: Value) -> Value:
        number = _find_number(cell, amounts)
        if isinstance(number, str) and not any(map(str.isdigit, number)):
            words.add(number)
            return None
        return number

    are_numbers = [any(column is number for number in numbers) for column in table.columns]
    kinds = ", ".join(
        f"{quote(column.name)} "
        + ("REAL" if is_number else "NUMERIC" if column.is_number else "TEXT")
        + (" COLLATE amount" if column.is_amount and not is_number else "")
        for column, is_number in zip(table.columns, are_numbers, strict=True)
    )
    other.execute(f"CREATE TABLE {quote(table.name)} ({kinds})")
    rows = db.execute(f"SELECT * FROM {quote(table.name)}")  # noqa: S608 (quoted)
    places = ", ".join("?" * len(table.columns))
    other.executemany(
        f"INSERT INTO {quote(table.name)} VALUES ({places})",  # noqa: S608 (quoted)
        (
            [
                _read(cell) if is_number else cell
                for cell, is_number in zip(row, are_numbers, strict=True)
            ]
            for row in rows
        ),
    )
    return words


def _find_number(cell: Value, amounts: AmountReader) -> Value:
    number = amounts.find_number(cell) if isinstance(cell, str) else None
    return cell if number is None else number


def _are_same(
    rows: Iterator[tuple[str, ...]], others: Iterator[tuple[str, ...]], *, is_ordered: bool
) -> bool:
    """Return whether two answers have the same rows, also in the same order if it matters."""
    left: Counter[tuple[str, ...] | None] = Counter()
    for one, two in zip_longest(rows, others):
        if one != two and is_ordered:
            return False
        if one != two:
            left[one] += 1
            left[two] -= 1
    return not any(left.values())


def _show_row(
    row: tuple[Value, ...], amounts: AmountReader, words: AbstractSet[str]
) -> tuple[str, ...]:
    """Return a row in which ``1,200.00`` and 1200 are written in the same way."""
    cells = (None if cell in words else _find_number(cell, amounts) for cell in row)
    return tuple(f"{cell:.12g}" if isinstance(cell, (int, float)) else str(cell) for cell in cells)
