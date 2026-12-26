"""Find questions whose answer depends on the last digits of a calculation.

A computer can't store 0.1 exactly, so ``net + tax`` can be 119.00000000000001 where the total is
119, and a shift from 8:10 to 16:10 lasts 7.999999999999998 hours. A question that compares or
counts such numbers runs again with rounded ones, and is refused if that changes the answer.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.tools._compared_values import find_compared_values
from hachi.tools._operands import find_operations, put_around
from hachi.tools._second_answer import IS_RANDOM, are_same

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    from hachi.tools._amounts import Value
    from hachi.tools._table_questions import Finding

_HAS_AN_ERROR = (
    "Computers store most decimals with a tiny error, so {text} gives {value!r} instead of "
    "{rounded}, and that changes the answer here. Write {better} there."
)
_DIGITS, _MORE_DIGITS = 6, 8
_TINY = 1e-8


@dataclass(slots=True)
class _Look:
    """Notes the places where a number arrives that has more digits than it needs.

    Attributes:
        seen: A number for each of these places, one with a tiny error if there is one.
    """

    seen: dict[int, float] = field(default_factory=dict)

    def note(self, place: int, value: Value) -> Value:
        """Pass on a value."""
        if isinstance(value, float) and _has_an_error(value) > _has_an_error(self.seen.get(place)):
            self.seen[place] = value
        return value


def find_tiny_errors(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return which numbers to round if a question compares them with their tiny errors.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long the other answers can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    if not any(find_operations(sql)) or IS_RANDOM.search(sql):
        return ""
    texts = {
        column.name.lower()
        for table in finding.used_tables
        for column in table.columns
        if not column.is_number
    }
    places = [each for each in find_compared_values(sql) if sql[slice(*each)].lower() not in texts]
    look = _Look()
    db.create_function("look_at_digits", 2, look.note, deterministic=True)
    db.create_function("round_all", 2, _round, deterministic=True)
    limit()
    try:
        whole = put_around(sql, {place: n for n, place in enumerate(places)}, "look_at_digits")
        for _row in db.execute(whole) if places else ():
            pass
        found = [place for n, place in enumerate(places) if n in look.seen]
        if not found or not _changes(db, sql, found):
            return ""
        alone = found[0] if len(found) == 1 else None
        alone = alone or next((each for each in found if _changes(db, sql, found, [each])), None)
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise
        return ""  # Behind a UNION, an ORDER BY has to be the same as what it sorts.
    first = alone or max(found, key=lambda place: _has_an_error(look.seen[places.index(place)]))
    value = look.seen[places.index(first)]
    chosen = dict.fromkeys(sql[slice(*place)] for place in ([alone] if alone else found))
    return _HAS_AN_ERROR.format(
        text=sql[slice(*first)],
        value=value,
        rounded=f"{round(value, _DIGITS):.15g}",
        better=" and ".join(f"ROUND({text}, {_DIGITS})" for text in chosen),
    )


def _has_an_error(value: float | None) -> int:
    """Return 2 for a number with a tiny error, 1 for one with many digits, and 0 for others."""
    if value is None or value == round(value, _DIGITS):
        return 0
    return 2 if abs(value - round(value, _DIGITS)) < _TINY else 1


def _round(digits: int, value: Value) -> Value:
    return round(value, digits) if isinstance(value, float) else value


def _changes(
    db: sqlite3.Connection,
    sql: str,
    places: Sequence[tuple[int, int]],
    some: Sequence[tuple[int, int]] = (),
) -> bool:
    """Return whether an answer is another one if the numbers at some places are rounded.

    Args:
        db: The database with the tables.
        sql: The question.
        places: All places that matter.
        some: Those to round, if it isn't all of them. Then the answer has to be the same as the
            one with all of them.
    """

    def ask(places: Iterable[tuple[int, int]], digits: int) -> Iterator[tuple[str, ...]]:
        return _show(db.execute(put_around(sql, dict.fromkeys(places, digits), "round_all")))

    is_ordered = "order by" in sql.lower()
    if some:
        return are_same(ask(some, _DIGITS), ask(places, _DIGITS), is_ordered=is_ordered)
    if are_same(_show(db.execute(sql)), ask(places, _DIGITS), is_ordered=is_ordered):
        return False
    # If the digits between matter, the numbers are small, and no error.
    return are_same(ask(places, _MORE_DIGITS), ask(places, _DIGITS), is_ordered=is_ordered)


def _show(rows: Iterable[tuple[Value, ...]]) -> Iterator[tuple[str, ...]]:
    for row in rows:
        yield tuple(f"{cell:.4f}" if isinstance(cell, float) else str(cell) for cell in row)
