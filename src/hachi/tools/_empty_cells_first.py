"""Find questions whose first rows are first only because they have no value.

SQLite puts them in front, so the cheapest product would be the one without a price.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.tools._second_answer import IS_RANDOM, are_same
from hachi.tools._select_items import WORD

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator, Sequence

    from hachi.tools._table_questions import Finding

_EMPTY_FIRST = (
    "ORDER BY puts rows without a value in {term} first, and that changes the answer here. Write "
    "{term} NULLS LAST, or {term} NULLS FIRST if you want these rows."
)
_LAST = " NULLS LAST"
_TAKES_THE_FIRST = frozenset({"row_number", "rank", "dense_rank", "first_value"})
_ENDS_AN_ORDER = frozenset({"limit", ")", ";", "rows", "range", "groups"})
_SAYS_WHERE = frozenset({"desc", "nulls"})


@dataclass(slots=True)
class _Bracket:
    """What is being read of a question, or of a bracket in it.

    Attributes:
        function: What stands in front of the bracket.
        takes_the_first: Whether it gives numbers to rows by their order, as ``ROW_NUMBER`` does.
        terms: Where each part of its ``ORDER BY`` begins and ends.
        begin: Where the part begins that is being read, or None outside of an ``ORDER BY``.
        end: Where the last word of it ends.
        says_where: Whether this part says itself where rows without a value come.
    """

    function: str = ""
    takes_the_first: bool = False
    terms: list[tuple[int, int]] = field(default_factory=list)
    begin: int | None = None
    end: int = 0
    says_where: bool = False

    def finish_term(self) -> None:
        """End the part that is being read."""
        if self.begin is not None and self.end > self.begin and not self.says_where:
            self.terms.append((self.begin, self.end))
        self.begin, self.says_where = None, False


def find_empty_cells_first(
    db: sqlite3.Connection,
    _other: sqlite3.Connection,
    finding: Finding,
    limit: Callable[[], object],
) -> str:
    """Return what to change if rows without a value take the place of the first ones.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long the question can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    terms = [] if IS_RANDOM.search(sql) else sorted(_find_terms(sql))
    if not terms:
        return ""
    limit()

    def _changes_the_answer(places: Sequence[tuple[int, int]]) -> bool:
        better = sql
        for _, end in reversed(places):
            better = better[:end] + _LAST + better[end:]
        rows, others = (map(_show, db.execute(asked)) for asked in (sql, better))
        return not are_same(rows, others, is_ordered=False)

    if not _changes_the_answer(terms):
        return ""
    begin, end = next((each for each in terms if _changes_the_answer([each])), terms[0])
    return _EMPTY_FIRST.format(term=sql[begin:end].strip())


def _show(row: tuple[object, ...]) -> tuple[str, ...]:
    return tuple(map(str, row))


def _find_terms(sql: str) -> Iterator[tuple[int, int]]:
    """Yield where each part of an ``ORDER BY`` begins and ends that chooses the first rows."""
    words = [found for found in WORD.finditer(sql) if not found[0].startswith(("--", "/*"))]
    names = ["", "", *(found[0].lower() for found in words)]
    brackets, closed = [_Bracket()], _Bracket()
    for place, found in enumerate(words, 2):
        word, before = names[place], names[place - 1]
        bracket = brackets[-1]
        if word in _ENDS_AN_ORDER:
            bracket.finish_term()
        if word == "limit" or (word == ")" and bracket.takes_the_first):
            yield from bracket.terms
            bracket.terms = []
        if word == "(":
            ranks = before == "over" and closed.function in _TAKES_THE_FIRST
            brackets.append(_Bracket(before, ranks))
        elif word == ")" and len(brackets) > 1:
            closed = brackets.pop()
            brackets[-1].end = found.end()
        elif word == "," and bracket.begin is not None:
            bracket.finish_term()
            bracket.begin = found.end()
        elif word == "by" and before == "order":
            bracket.terms, bracket.begin = [], found.end()
        elif bracket.begin is not None:
            bracket.end = found.end()
            bracket.says_where = bracket.says_where or word in _SAYS_WHERE
