"""Find questions that sort texts such as ``Room 10`` letter by letter.

A column of nothing but weeks is sorted by their number. For names, and for weeks beside a word such
as ``Holiday``, nobody knows whether the order of the letters is wanted. So it stays, and a remark
names the other one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.tools._column_uses import find_meanings
from hachi.tools._dotted_numbers import compare_parts
from hachi.tools._file_table import show_name
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows
from hachi.tools._sorted_places import find_sorted_names, write_orders

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from hachi.tools._table_questions import Finding

_GOES_BY_LETTER = (
    "{name} was compared letter by letter, so {above!r} is above {below!r}. To compare the numbers "
    "in it, write COLLATE parts behind it: {example} COLLATE parts."
)


@dataclass(slots=True)
class _Look:
    """Compares two texts by their numbers if both have one, and else letter by letter.

    Attributes:
        lost: The first two texts whose order is another one by their letters. By their numbers, the
            first one is below the second one.
    """

    lost: tuple[str, str] | None = None

    def compare(self, first: str, second: str) -> int:
        """Return the order of two texts."""
        by_letters = (first > second) - (first < second)
        if not all(any(map(str.isdigit, text)) for text in (first, second)):
            return by_letters
        order = compare_parts(first, second)
        if order != by_letters:
            self.lost = self.lost or ((first, second) if order < 0 else (second, first))
        return order


def find_numbers_among_words(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Add a remark if the numbers in some texts would give another answer than their letters.

    Args:
        db: The database with the tables.
        finding: The question. It gets the remark.
        limit: Limits how long the second answer can take.

    Returns:
        An empty text, because such a question is answered.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    columns = [column for table in finding.used_tables for column in table.columns]
    columns = [
        column
        for column in columns
        if column.dotted.numbered.can_be_numbered and not (column.is_date or column.is_code)
    ]
    places = find_sorted_names(sql, find_meanings(finding, columns)) if columns else {}
    if not places or IS_RANDOM.search(sql):
        return ""
    look = _Look()
    db.create_collation("numbers_first", look.compare)
    limit()
    rows = show_rows(db.execute(sql))
    others = show_rows(db.execute(write_orders(sql, dict.fromkeys(places, "numbers_first"))))
    is_same = are_same(rows, others, is_ordered="order by" in sql.lower())
    if look.lost and not is_same:
        (place, name), *_rest = places.items()
        column = next(column for column in columns if column.name.lower() == name)
        above, below = look.lost
        remark = _GOES_BY_LETTER.format(
            name=show_name(column.name),
            above=above,
            below=below,
            example=sql[place.start : place.end],
        )
        finding.remarks.append(remark)
    return ""
