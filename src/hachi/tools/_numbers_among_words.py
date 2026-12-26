"""Find questions that sort texts such as ``Week 10`` and ``Room 10`` letter by letter.

Nobody knows for each of them whether the order of the letters is wanted. So it stays, and a remark
names the other one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING

from hachi.tools._dotted_numbers import compare_parts
from hachi.tools._file_table import choose_kind, quote
from hachi.tools._numbered_texts import find_shape, read_shape
from hachi.tools._second_answer import IS_RANDOM, changes_the_answer
from hachi.tools._select_items import WORD, unquote
from hachi.tools._sorted_places import find_sorted_places, write_orders

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from hachi.tools._sorted_places import Place
    from hachi.tools._table_questions import Finding

_GOES_BY_LETTER = (
    "{name} was compared letter by letter, so {above!r} is above {below!r}. To compare the numbers "
    "in it, write COLLATE parts behind it: {name} COLLATE parts."
)
_CELLS_TO_LOOK_AT = 1_000


@dataclass(slots=True)
class _Look:
    """Compares two texts by their numbers if both are like the cells, or else letter by letter.

    Attributes:
        shapes: What the cells have around their numbers, such as ``Week 0``.
        lost: For the number of a place the first two texts whose order is another one by their
            letters. By their numbers, the first one is below the second one.
    """

    shapes: set[str]
    lost: dict[int, tuple[str, str]] = field(default_factory=dict)

    def compare(self, place: int, first: str, second: str) -> int:
        """Return the order of two texts."""
        by_letters = (first > second) - (first < second)
        shape = read_shape(first)
        if shape not in self.shapes or read_shape(second) != shape:
            return by_letters
        order = compare_parts(first, second)
        if order != by_letters and place not in self.lost:
            self.lost[place] = (first, second) if order < 0 else (second, first)
        return order


def find_numbers_among_words(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Add a remark if the numbers in some texts would give another answer than their letters.

    Args:
        db: The database with the tables.
        finding: The question. It gets the remark.
        limit: Limits how long this can take.

    Returns:
        An empty text, because such a question is answered.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    places = [place for place in find_sorted_places(sql) if not _lists_pairs(sql, place)]
    if not places or IS_RANDOM.search(sql) or not (shapes := _find_shapes(db, finding)):
        return ""
    look = _Look(shapes)
    orders = {place: f"numbers_first_{number}" for number, place in enumerate(places)}
    for number, order in enumerate(orders.values()):
        db.create_collation(order, partial(look.compare, number))
    limit()
    for _row in db.execute(write_orders(sql, orders)):
        pass
    lost = {places[number]: texts for number, texts in look.lost.items()}

    def _changes(*chosen: Place) -> bool:
        better = write_orders(sql, {place: orders[place] for place in chosen})
        return changes_the_answer(db, sql, better)

    if not lost or not _changes(*lost):
        return ""
    alone = [place for place in lost if len(lost) == 1 or _changes(place)]
    for place in alone or lost:
        above, below = lost[place]
        name = " ".join(sql[slice(*place)].split())
        finding.remarks.append(_GOES_BY_LETTER.format(name=name, above=above, below=below))
    return ""


def _lists_pairs(sql: str, place: Place) -> bool:
    """Return whether a place is the first name in ``a.sku < b.sku``.

    That lists each pair of rows once, and any order does.
    """
    name = re.escape(sql[slice(*place)].rpartition(".")[2])
    pattern = re.compile(rf"\s*[<>]=?\s*[^\s.]+\s*\.\s*{name}(?!\w)", re.IGNORECASE)
    return bool(pattern.match(sql, place.end))


def _find_shapes(db: sqlite3.Connection, finding: Finding) -> set[str]:
    """Return what is around the numbers in each column of texts that the question names."""
    words = {unquote(word).lower() for word in WORD.findall(finding.sql)}
    shapes = set()
    for table in finding.used_tables:
        for column in table.columns:
            is_text = choose_kind(column) == "TEXT" and not column.is_date
            if is_text and column.name.lower() in words:
                source = f"{quote(table.name)} LIMIT {_CELLS_TO_LOOK_AT}"
                cells = db.execute(f"SELECT {quote(column.name)} FROM {source}")  # noqa: S608 (quoted)
                shapes.add(find_shape(cell for (cell,) in cells if cell))
    return shapes - {""}
