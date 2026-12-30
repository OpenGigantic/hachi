"""Find questions that lose the last day of a period.

``'2026-01-31 14:30'`` is above ``'2026-01-31'``, so ``BETWEEN '2026-01-01' AND '2026-01-31'``
leaves it out. The question also runs with the end of that day.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.tools._file_table import show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

    from hachi.tools._quoted_texts import QuotedText
    from hachi.tools._table_questions import Finding

_ENDS_TOO_EARLY = (
    "{day!r} is the beginning of that day, so a time such as '{day} 14:30' is after it, and that "
    "changes the answer here. Compare whole days, as in date(to_date({name})) <= {day!r}. To go "
    "by the time, write '{day} 00:00'."
)
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_IS_THE_LAST = re.compile(
    r"(?:<=|(?<![-<>])>|\bbetween\b(?:(?!\bbetween\b|\band\b).)*\band)\s*$",
    re.IGNORECASE | re.DOTALL,
)
_IS_THE_LAST_BEFORE = re.compile(r"\s*(?:>=|<(?![<=>]))")
_AFTER_EACH_TIME = "~"  # It is above the space and the T in front of a time.


def find_early_ends(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a question leaves out times of the last day that it names.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long the second answer can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    days = [each for each in read_quoted_texts(sql) if _is_last(each)]
    if not days or IS_RANDOM.search(sql):
        return ""
    limit()
    parts, done = [], 0
    for each in days:
        end = each.found.end() - 1
        parts += [sql[done:end], _AFTER_EACH_TIME]
        done = end
    whole = "".join([*parts, sql[done:]])
    shown = show_rows(db.execute(sql)), show_rows(db.execute(whole))
    if are_same(*shown, is_ordered="order by" in sql.lower()):
        return ""
    return _ENDS_TOO_EARLY.format(day=days[0].text, name=show_name(days[0].name or "..."))


def _is_last(each: QuotedText) -> bool:
    if each.inside or not _DAY.fullmatch(each.text):
        return False
    sql, start, end = each.found.string, each.found.start(), each.found.end()
    return bool(_IS_THE_LAST.search(sql[:start]) or _IS_THE_LAST_BEFORE.match(sql, end))
