"""Find questions in which versions lose their order.

A column of versions has an order of its own, in which 3.10 is above 3.9. ``MAX(version)`` goes by
it, but its result is a text like any other, and then 3.9 is above 3.10.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._column_uses import find_meanings
from hachi.tools._file_table import show_name
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows
from hachi.tools._select_items import find_ordered_items, unquote
from hachi.tools._written_dates import is_put_in_order

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from hachi.tools._table_questions import Finding

_LOSES_ITS_ORDER = (
    "Behind a function or under another name, SQLite compares {name} letter by letter, so '3.9' is "
    "above '3.10', and that changes the answer here. Write COLLATE parts behind it: {example}."
)
_ORDER = " COLLATE parts"
_KEEPS_A_TEXT = (
    r"\b(?:max|min|coalesce|ifnull|nullif|trim|upper|lower|cast)\s*\([^()]*{name}[^()]*\)"
)
_TEXTS = re.compile(r"'(?:[^']|'')*'")
_IS_EXACT = re.compile(r"\s*collate\b", re.IGNORECASE)
_NUMBER = re.compile(r"[0-9]+")


def find_codes_out_of_order(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a question compares versions as if they were other texts.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long this can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    used = [column for table in finding.used_tables for column in table.columns]
    codes = [column for column in used if column.is_code]
    if not codes or IS_RANDOM.search(finding.sql):
        return ""
    sql = finding.sql
    names = [name for name, inside in find_meanings(finding, codes).items() if inside]
    places = sorted(_find_places(sql, names), key=lambda place: place[1])
    if not places:
        return ""
    whole = sql
    for _start, end in reversed(places):
        whole = whole[:end] + _ORDER + whole[end:]
    limit()
    rows, others = (show_rows(db.execute(each)) for each in (sql, whole))
    if are_same(rows, others, is_ordered="order by" in sql.lower()):
        return ""
    # A column alone keeps its order, so the mistake is at another place, if there is one.
    own_names = {column.name.lower() for column in codes}
    texts = [sql[start:end] for start, end in places]
    example = next((text for text in texts if unquote(text).lower() not in own_names), texts[0])
    return _LOSES_ITS_ORDER.format(name=show_name(codes[0].name), example=example + _ORDER)


def _find_places(sql: str, names: list[str]) -> set[tuple[int, int]]:
    """Return where the order of the codes matters, without the places that say how to compare."""
    code = _TEXTS.sub(lambda text: "_" * len(text[0]), sql)
    name = f"(?:{'|'.join(map(write_pattern, names))})"
    found = {
        each.span()
        for pattern in (name, _KEEPS_A_TEXT.replace("{name}", name))
        for each in re.finditer(pattern, code, re.IGNORECASE)
        if is_put_in_order(code, *each.span())
    }
    for place, (start, end) in find_ordered_items(sql).items():
        number = _NUMBER.match(code, place)
        if number and re.search(name, code[start:end], re.IGNORECASE):
            found.add(number.span())
    return {(start, end) for start, end in found if not _IS_EXACT.match(code, end)}
