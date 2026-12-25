"""Find words such as TBC that a question for missing values overlooks.

People write TBC, a question mark, or a word of their language where they don't know a price yet.
For SQLite that is a value, so ``price IS NULL`` finds only the empty cells, and ``COUNT(price)``
counts the word. The question also runs on tables in which these words are missing values.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._column_uses import find_meanings, find_uses
from hachi.tools._file_table import show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import IS_RANDOM, are_same, copy_table, copy_the_rest
from hachi.tools._words_among_dates import CopyWithoutWords

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterable

    from hachi.tools._file_table import Column
    from hachi.tools._table_questions import Finding

_IS_NO_VALUE = (
    "{word!r} in {name} is no {kind}, but SQLite doesn't count it as missing, and that changes "
    "the answer here. Use {read}({name}), which has no value there, or CAST({name} AS TEXT) if "
    "such a word is a value."
)
_RARELY = 5  # One of so many cells.
_BETWEEN_TEXTS = re.compile(r"\s*[,;|\n]\s*")  # In what GROUP_CONCAT gives.


def find_words_for_no_value(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a question overlooks words that stand for no value.

    A question whose answer shows such a word is answered, and one that names it, too.

    Args:
        db: The database with the tables.
        other: An empty one with the same functions. It gets the tables without the words.
        finding: The question.
        limit: Limits what a question can do in the other one, and for how long.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    columns = [
        column
        for table in finding.used_tables
        for column in table.columns
        if _has_words_for_no_value(column)
    ]
    if not columns or IS_RANDOM.search(finding.sql):
        return ""
    meanings = find_meanings(finding, columns)
    asked = find_uses(finding.sql, meanings).if_missing
    columns = [column for column in columns if column.name.lower() in asked]
    if not columns:
        return ""
    texts = read_quoted_texts(finding.sql)
    copy = CopyWithoutWords(columns, None, {text.text for text in texts if meanings.get(text.name)})
    for table in finding.tables:
        copy_table(db, other, table, copy.find_change)
    copy_the_rest(db, other, finding)
    limit()
    rows = db.execute(finding.sql).fetchall()
    shown = map(copy.show, rows), map(copy.show, other.execute(finding.sql))
    if are_same(*shown, is_ordered=False) or _show_a_word(rows, copy.words.values()):
        return ""
    name = min(copy.words)
    is_date = any(column.name == name and column.is_date for column in columns)
    return _IS_NO_VALUE.format(
        word=min(copy.words[name]),
        name=show_name(name),
        kind="date" if is_date else "number",
        read="to_date" if is_date else "to_number",
    )


def _has_words_for_no_value(column: Column) -> bool:
    """Return whether the words in a column stand for a missing value.

    Among sizes, such as 38 and M, a word is a value like each other one. So among whole numbers,
    it has to be rare.
    """
    if column.has_words_among_dates:
        return True
    has_measures = bool(column.amount or column.points)
    is_rare = column.words * _RARELY <= column.values and len(column.different_words) < _RARELY
    return column.has_words and column.words > 0 and (has_measures or is_rare)


def _show_a_word(rows: Iterable[tuple[object, ...]], words: Iterable[set[str]]) -> bool:
    """Return whether an answer shows one of the words, also in a list of texts."""
    known = set().union(*words)
    texts = (cell for row in rows for cell in row if isinstance(cell, str))
    return any(not known.isdisjoint((text, *_BETWEEN_TEXTS.split(text))) for text in texts)
