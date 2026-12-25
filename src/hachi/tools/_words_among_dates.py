"""Find words such as TBD that a question takes for a late date, or for a high version.

In a column with 2026-02-28 and TBD, SQLite puts TBD after each date, because letters are above
digits. Among versions, unknown is above 3.11 in the same way. So the question also runs on tables
that don't have these words.
"""

from __future__ import annotations

import re
from dataclasses import replace
from functools import cached_property
from typing import TYPE_CHECKING

from hachi.tools._amounts import is_missing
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
    "{words} in {name} {is_no}, but SQLite compares {them} with the versions, and that changes the "
    "answer here. Add {name} GLOB '*[0-9]*' to the conditions to leave such words out, or name the "
    "word in one, as in {name} = {word!r}."
)
# These give nothing for a word, so what a question does with the result can't be wrong.
_READS_A_DATE = re.compile(
    r"\b(?:to_date|strftime|date|time|datetime|julianday|unixepoch)\s*"
    r"\((?:[^()'\"]|'[^']*'|\"[^\"]*\")*\)",
    re.IGNORECASE,
)
_IS_ABOVE_OR_BELOW = re.compile(r"(?:(?<!<)>=?|<=?|\bbetween)\s*$", re.IGNORECASE)
_TAKES_THE_LAST = re.compile(
    r"\border\s+by\b.*\bdesc\b.*\blimit\b|\bfirst_value\s*\(.*\border\s+by\b[^)]*\bdesc\b",
    re.IGNORECASE | re.DOTALL,
)
_RANKS_THE_LAST = re.compile(  # Such as the first row of each group.
    r"\bover\s*\([^()]*\border\s+by\b[^()]*\bdesc\b[^()]*\)\s*(?:as\s+)?(?P<name>\w+)\b"
    r"(?=.*\b(?P=name)\s*(?:=|<|between\b|in\b))",
    re.IGNORECASE | re.DOTALL,
)
_GOES_DOWN = re.compile(r"\border\s+by\b[^()]*\bdesc\b", re.IGNORECASE)
_AT_AN_END = " ,;|/\n"  # In a list, around a word that was left out.
_ARE_THE_LAST = frozenset({"latest", "Latest", "newest", "current"})  # Among versions.
_MOST_SHOWN = 3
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
        if column.has_words_among_dates or (column.is_code and (column.words or any(column.gaps)))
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
    instead = None if compared else "" if _takes_the_last(rest.sql) else _AFTER_ALL
    # A question such as due = 'TBD' OR due > '2026-03-01' sees to this word itself.
    named = _ARE_THE_LAST | {text.text for text in texts if meanings.get(text.name)}
    goes_down = bool(_GOES_DOWN.search(rest.sql))
    copy = CopyWithoutWords(columns, instead, named, goes_down=goes_down)
    for table in finding.tables:
        copy_table(db, other, table, copy.find_change)
    copy_the_rest(db, other, finding)
    limit()
    # A version is in its place, whether a word is before or behind all of them.
    is_ordered = uses.is_sorted_by_them and not all(column.is_code for column in columns)
    end = None if uses.is_sorted_by_them else uses.limit
    for asked in dict.fromkeys((finding.sql, finding.sql[:end])):
        shown = map(copy.show, db.execute(asked)), map(copy.show, other.execute(asked))
        if are_same(*shown, is_ordered=is_ordered):
            return ""
    name, words = min(copy.words.items())
    word = min(words) if instead == _AFTER_ALL else max(words)
    if any(column.name == name and column.is_code for column in columns):
        is_one = len(words) == 1
        return _NO_VERSION.format(
            words=" and ".join(map(repr, sorted(words)[:_MOST_SHOWN])),
            is_no="is no version" if is_one else "are no versions",
            them="it" if is_one else "them",
            name=show_name(name),
            word=word,
        )
    place = "before" if word < "0" else "after"
    return _NO_DATE.format(word=word, name=show_name(name), place=place)


def _takes_the_last(sql: str) -> bool:
    """Return whether a question shows only the last ones, such as the highest version."""
    return bool(_TAKES_THE_LAST.search(sql) or _RANKS_THE_LAST.search(sql))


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
        self,
        columns: Sequence[Column],
        instead: str | None,
        named: Collection[str],
        *,
        goes_down: bool = False,
    ) -> None:
        """Take the columns, what to write for a word in them, and the words that stay."""
        self.words: dict[str, set[str]] = {}
        self._columns = columns
        self._instead = instead
        self._goes_down = goes_down
        self._named = named
        self._missing: set[Value] = {instead}

    def find_change(self, column: Column) -> Change | None:
        """Return what to write for the cells of a column, or None if it stays as it is."""
        if not any(column is each for each in self._columns):
            return None

        def _write(cell: Value) -> Value:
            if not isinstance(cell, str) or cell in self._named or not _is_word(cell):
                return cell
            # In a list that goes down, a missing version is the last one, and that is right.
            if self._instead and self._goes_down and column.is_code and is_missing(cell):
                return cell
            self.words.setdefault(column.name, set()).add(cell)
            self._missing.add(cell)
            return self._instead

        return choose_kind(column) if column.is_code else "TEXT", _write

    def show(self, row: tuple[Value, ...]) -> tuple[str, ...]:
        """Return a row of an answer without the words, also inside a longer text."""
        texts = ("" if cell is None else str(cell) for cell in row)
        return tuple(self._any_word.sub("", text).strip(_AT_AN_END) for text in texts)

    @cached_property
    def _any_word(self) -> re.Pattern[str]:
        """Finds the words that were left out. The tables have to be written before."""
        words = sorted(filter(None, map(str, self._missing)), key=len, reverse=True)
        return re.compile("|".join(map(re.escape, words)) or "(?!)")
