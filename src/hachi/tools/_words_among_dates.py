"""Find words such as TBD that a question takes for a late date, or for a high version.

In a column with 2026-02-28 and TBD, SQLite puts TBD after each date, because letters are above
digits. Among versions, unknown is above 3.11 in the same way. So the question also runs on tables
that don't have these words.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING

from hachi.tools._column_uses import find_meanings, find_uses
from hachi.tools._file_table import choose_kind, show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import IS_RANDOM, are_same, copy_table, copy_the_rest

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Collection, Sequence

    from hachi.tools._amounts import Value
    from hachi.tools._column_uses import Meanings
    from hachi.tools._file_table import Column
    from hachi.tools._quoted_texts import QuotedText
    from hachi.tools._second_answer import Change
    from hachi.tools._table_questions import Finding

_NO_DATE = (
    "{word!r} in {name} is no date, but SQLite puts it {place} each date, and that changes the "
    "answer here. Use to_date({name}), which has no value there."
)
_NO_VERSION = (
    "{word!r} in {name} is no version, but it is above all of them, and that changes the answer "
    "here. Add {name} GLOB '*[0-9]*' to the conditions to leave such words out, or name the word "
    "in one, as in {name} = {word!r}."
)
# These give nothing for a word, so what a question does with the result can't be wrong.
_READS_A_DATE = re.compile(
    r"\b(?:to_date|strftime|date|time|datetime|julianday|unixepoch)\s*"
    r"\((?:[^()'\"]|'[^']*'|\"[^\"]*\")*\)",
    re.IGNORECASE,
)
_IS_ABOVE_OR_BELOW = re.compile(r"(?:(?<!<)>=?|<=?|\bbetween)\s*$", re.IGNORECASE)
_TAKES_THE_LAST = re.compile(r"\border\s+by\b.*\bdesc\b.*\blimit\b", re.IGNORECASE | re.DOTALL)
_ARE_THE_LAST = frozenset({"latest", "Latest", "newest", "current"})  # Among versions.
_AFTER_ALL = "\U0010ffff"


def find_words_among_dates(
    db: sqlite3.Connection, other: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if words among the dates give another answer.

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
        if column.has_words_among_dates or (column.is_code and column.words)
    ]
    if not columns or IS_RANDOM.search(finding.sql):
        return ""
    rest = replace(finding, sql=_READS_A_DATE.sub(_write_nothing, finding.sql))
    meanings = find_meanings(rest, columns)
    uses = find_uses(rest.sql, meanings)
    texts = list(read_quoted_texts(rest.sql))
    compared = uses.compared.union(*(_find_limited(text, rest.sql, meanings) for text in texts))
    names = compared or uses.by_size
    columns = [column for column in columns if column.name.lower() in names]
    if not columns:
        return ""
    instead = None if compared else "" if _TAKES_THE_LAST.search(rest.sql) else _AFTER_ALL
    # A question such as due = 'TBD' OR due > '2026-03-01' sees to this word itself.
    named = _ARE_THE_LAST | {text.text for text in texts if meanings.get(text.name)}
    copy = CopyWithoutWords(columns, instead, named)
    for table in finding.tables:
        copy_table(db, other, table, copy.find_change)
    copy_the_rest(db, other, finding)
    limit()
    is_ordered = uses.is_sorted_by_them
    for asked in dict.fromkeys((finding.sql, finding.sql[: None if is_ordered else uses.limit])):
        shown = map(copy.show, db.execute(asked)), map(copy.show, other.execute(asked))
        if are_same(*shown, is_ordered=is_ordered):
            return ""
    name, words = min(copy.words.items())
    word = min(words) if instead == _AFTER_ALL else max(words)
    if any(column.name == name and column.is_code for column in columns):
        return _NO_VERSION.format(word=word, name=show_name(name))
    place = "before" if word < "0" else "after"
    return _NO_DATE.format(word=word, name=show_name(name), place=place)


def _write_nothing(call: re.Match[str]) -> str:
    """Return ``NULL`` with spaces, so that all that is behind the call keeps its place."""
    return "NULL".ljust(len(call[0]))


def _is_word(cell: str) -> bool:
    return bool(cell) and not any(map(str.isdigit, cell))


def _find_limited(text: QuotedText, sql: str, meanings: Meanings) -> frozenset[str]:
    """Return the columns that are above or below a text, as in ``substr(due, 1, 4) > '2025'``."""
    is_limit = _IS_ABOVE_OR_BELOW.search(sql[: text.found.start()])
    return meanings.get(text.name, frozenset()) if is_limit else frozenset()


class CopyWithoutWords:
    """Writes the tables without the words in some columns.

    Attributes:
        words: The words in each of these columns.
    """

    def __init__(
        self, columns: Sequence[Column], instead: str | None, named: Collection[str]
    ) -> None:
        """Take the columns, what to write for a word in them, and the words that stay."""
        self.words: dict[str, set[str]] = {}
        self._columns = columns
        self._instead = instead
        self._named = named
        self._missing: set[Value] = {instead}

    def find_change(self, column: Column) -> Change | None:
        """Return what to write for the cells of a column, or None if it stays as it is."""
        if not any(column is each for each in self._columns):
            return None

        def _write(cell: Value) -> Value:
            if not isinstance(cell, str) or cell in self._named or not _is_word(cell):
                return cell
            self.words.setdefault(column.name, set()).add(cell)
            self._missing.add(cell)
            return self._instead

        return choose_kind(column) if column.is_code else "TEXT", _write

    def show(self, row: tuple[Value, ...]) -> tuple[str, ...]:
        """Return a row of an answer, in which each word is written in the same way."""
        return tuple("" if cell in self._missing else str(cell) for cell in row)
