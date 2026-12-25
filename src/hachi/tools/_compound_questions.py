"""Look at the questions that put the rows of several SELECTs together, such as with UNION.

SQLite goes by the place of a column, and takes the number 101 and the text 101 for different
values. It says nothing about either, and the answer looks right.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING

from hachi.tools._select_items import WORD, asks_for_all_columns, find_ordered_items

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from collections.abc import Set as AbstractSet

_OPERATORS = frozenset({"union", "except", "intersect"})
# Behind these words, a question compares each column that it names.
_COMPARE_ALL = frozenset({"distinct", "where", "having", "by", "on", "using"})
_COMPARE_ONE = frozenset({"=", "<", ">", "!", "is", "not", "in", "between"})
_ALL_COLUMNS = re.compile(r"\bdistinct \*|\bnatural\b")
_ASKS_FOR_NO_VALUE = re.compile(r"\S+ is (?:not )?null\b")
# A question that calls itself may have no end.
_FIRST_ROWS = "SELECT * FROM part LIMIT 1000000"


@dataclass(frozen=True, slots=True)
class MixedKinds:
    """A column with numbers in one part and digits as text in another.

    Attributes:
        column: Its name.
        has_decimals: Whether one of them has decimals, so that 80.50 and 80.5 are the same.
    """

    column: str
    has_decimals: bool


@dataclass(frozen=True, slots=True)
class Compound:
    """Several SELECTs whose rows a question puts together.

    Attributes:
        parts: Each SELECT, as a question of its own.
        columns: The names of the columns of each one, in lower case.
        is_union_all: Whether it only collects the rows, and doesn't look for equal ones.
        is_searched: Whether a value is looked for in its rows, with ``IN``.
        outside: The question around it, or empty if there is nothing around it.
        order: Its own ``ORDER BY``, which can name a column by its place.
    """

    parts: Sequence[str]
    columns: Sequence[Sequence[str]]
    is_union_all: bool
    is_searched: bool
    outside: str
    order: str

    def mixes_columns(self, known: AbstractSet[str]) -> bool:
        """Return whether a column of a file is below another one, as far as their names tell.

        Args:
            known: The names of the columns in the files, in lower case. Only the first SELECT
                has to name anything else, such as a label or a sum (BB-838).
        """
        first, *others = self.columns
        if any(names != first and sorted(names) == sorted(first) for names in others):
            return True
        if not any(map(asks_for_all_columns, self.parts)):
            return False
        pairs = (pair for names in others for pair in zip(first, names, strict=False))
        return any(above != name and {above, name} <= known for above, name in pairs)

    def find_mixed_kinds(self, db: sqlite3.Connection) -> MixedKinds | None:
        """Return a compared column with numbers in one part and digits as text in another."""
        places = [place for place, name in enumerate(self.columns[0]) if self._compares(name)]
        if not places:
            return None
        names = ", ".join(f"c{place}" for place in range(len(self.columns[0])))
        kinds = ", ".join(
            f"MAX(typeof(c{place}) IN ('integer', 'real')), "
            f"MAX(typeof(c{place}) = 'text' AND c{place} GLOB '[-+0-9]*'), "
            f"MAX(c{place} GLOB '*[0-9].[0-9]*' AND c{place} NOT GLOB '*.0')"
            for place in places
        )
        found = []
        for part in self.parts:
            # The parts are the question, which can only read.
            sql = f"WITH part({names}) AS ({part}\n) SELECT {kinds} FROM ({_FIRST_ROWS})"  # noqa: S608
            found.append(db.execute(sql).fetchone())
        for number, place in enumerate(places):
            numbers = {part for part, row in enumerate(found) if row[3 * number]}
            texts = {part for part, row in enumerate(found) if row[3 * number + 1]}
            if numbers and texts and len(numbers | texts) > 1:
                has_decimals = any(row[3 * number + 2] for row in found)
                return MixedKinds(self.columns[0][place], has_decimals)
        return None

    def _compares(self, column: str) -> bool:
        if not self.is_union_all or self.is_searched:
            return True
        if self._is_in_order(column):
            return True
        code = " ".join(word for word, _start, _end in _read_words(_spell_out(self.outside)))
        if _ALL_COLUMNS.search(code):
            return True
        code = re.sub(r"\S+ \. ", "", code)  # Such as p.id, where p is a table.
        code = re.sub(r"\b(?:min|max) \( ", "< ", code)  # They compare what they get.
        words = [word.strip('"`[]') for word in WORD.findall(_ASKS_FOR_NO_VALUE.sub("", code))]
        first = next(
            (place for place, word in enumerate(words) if word in _COMPARE_ALL), len(words)
        )
        return any(
            word == column
            and (place > first or not _COMPARE_ONE.isdisjoint(words[max(0, place - 1) : place + 2]))
            for place, word in enumerate(words)
        )

    def _is_in_order(self, column: str) -> bool:
        words = [word.strip('"`[]') for word, _start, _end in _read_words(self.order)]
        places = {place for place, name in enumerate(self.columns[0], 1) if name == column}
        return any(
            word == column or (before in ("by", ",") and word.isdecimal() and int(word) in places)
            for before, word in pairwise(words)
        )


def _spell_out(sql: str) -> str:
    """Return *sql* with what is meant instead of the names and places in ``GROUP BY 1``."""
    parts, done = [], 0
    for place, (start, end) in sorted(find_ordered_items(sql, with_groups=True).items()):
        found = WORD.match(sql, place)
        parts += [sql[done:place], sql[start:end]]
        done = found.end() if found else place
    return "".join([*parts, sql[done:]])


def find_compounds(db: sqlite3.Connection, sql: str) -> list[Compound]:
    """Return the places in *sql* where rows are put together, also those inside of brackets."""
    names = _read_with(sql)
    found = []
    for level, outside in _read_levels(sql):
        # The names of a WITH are known in each part.
        texts = [sql[begin:end].rstrip("; \n") for begin, end in level.spans]
        if level.start and (own_names := _read_with(sql[level.start :])):
            texts = [text if text.startswith(own_names) else own_names + text for text in texts]
            texts = [f"SELECT * FROM ({text}\n)" for text in texts] if names else texts  # noqa: S608
        parts = [text if names and text.startswith(names) else names + text for text in texts]
        columns = []
        with suppress(sqlite3.Error):  # Such as a part that needs a column from around it.
            for part in parts:
                cursor = db.execute(f"SELECT * FROM ({part}\n) LIMIT 0")  # noqa: S608 (the question)
                columns.append([str(column[0]).lower() for column in cursor.description])
        if len(columns) == len(parts):
            order = "" if level.end is None else sql[level.end : level.last]
            found.append(
                Compound(parts, columns, level.is_union_all, level.is_searched, outside, order)
            )
    return found


def _read_words(sql: str) -> Iterator[tuple[str, int, int]]:
    """Yield each word in lower case with its place, but no comment."""
    for found in WORD.finditer(sql):
        if not found[0].startswith(("--", "/*")):
            yield found[0].lower(), found.start(), found.end()


def _read_with(sql: str) -> str:
    """Return the WITH at the beginning of *sql*, or an empty text."""
    depth = 0
    for number, (word, start, _end) in enumerate(_read_words(sql)):
        if number == 0 and word != "with":
            break
        depth += (word == "(") - (word == ")")
        if word == "select" and depth == 0:
            return sql[:start]
    return ""


@dataclass(slots=True)
class _Level:
    """What was read so far behind an open bracket.

    Attributes:
        start: Where it begins.
        begin: Where the SELECT begins that is being read.
        is_searched: Whether ``IN`` is before the bracket.
        spans: Where each SELECT before that one begins and ends.
        is_union_all: Whether each word between them was ``UNION ALL``.
        end: Where the ``ORDER BY`` or the ``LIMIT`` for all of them begins.
        last: Where all of it ends.
        before: The last word.
    """

    start: int
    begin: int
    is_searched: bool = False
    spans: list[tuple[int, int]] = field(default_factory=list)
    is_union_all: bool = True
    end: int | None = None
    last: int = 0
    before: str = ""

    def read(self, word: str, start: int, end: int) -> None:
        if self.before in _OPERATORS:
            self.is_union_all = self.is_union_all and word == "all"
            self.begin = end if word == "all" else self.begin
        if word in _OPERATORS:
            self.spans.append((self.begin, start))
            self.begin = end
            self.is_union_all = self.is_union_all and word == "union"
        elif word in ("order", "limit") and self.end is None:
            self.end = start
        self.before = word

    def close(self, end: int) -> bool:
        """Add the last SELECT, and return whether there are several."""
        self.last = end
        if self.spans:
            self.spans.append((self.begin, end if self.end is None else self.end))
        return bool(self.spans)


def _read_levels(sql: str) -> Iterator[tuple[_Level, str]]:
    """Yield what is between two brackets if it has several SELECTs, and what is around it."""
    levels = [_Level(0, 0)]
    for word, start, end in _read_words(sql):
        if word == "(":
            levels.append(_Level(end, end, is_searched=levels[-1].before == "in"))
        elif word == ")" and len(levels) > 1:
            level = levels.pop()
            if level.close(start):
                yield level, f"{sql[: level.start]}{sql[start:]}"
        else:
            levels[-1].read(word, start, end)
    if levels[0].close(len(sql)):
        yield levels[0], ""
