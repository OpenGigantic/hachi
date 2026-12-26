"""Find forms of ``strftime`` that SQLite doesn't know, and texts that no form gives.

SQLite has no names of months, so ``strftime('%B', day)`` has no value for any date. It writes
January as ``01``, so ``strftime('%m', day) = '1'`` is never true.
"""

from __future__ import annotations

import re
from itertools import pairwise
from typing import TYPE_CHECKING

from hachi.tools._compared_values import find_comparisons
from hachi.tools._second_answer import IS_RANDOM, are_same, show_rows
from hachi.tools._select_items import unquote
from hachi.tools._written_dates import read_written_dates

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator

    from hachi.tools._table_questions import Finding
    from hachi.tools._written_dates import WrittenDate

_IS_UNKNOWN = "SQLite's strftime doesn't know {part!r}, so it gives no value for any date. {advice}"
_NAME_OF_A_MONTH = (
    "For the names of the months, use CASE strftime('%m', {day}) WHEN '01' THEN 'January' WHEN "
    "'02' THEN 'February' and so on, with END behind the last one."
)
_NAME_OF_A_DAY = (
    "For the days of the week, use CASE strftime('%w', {day}) WHEN '0' THEN 'Sunday' WHEN '1' "
    "THEN 'Monday' and so on, with END behind the last one."
)
_SHORT_YEAR = "For the last two digits of the year, use substr(strftime('%Y', {day}), 3)."
_WITHOUT_ZEROS = (
    "For a number without a zero in front, use CAST(strftime('%m', {day}) AS INTEGER), and the "
    "same with '%d' or '%H'."
)
_IN_GENERAL = "It knows %Y, %m, %d, %H, %M, %S, %j for the day of the year, and %w for the weekday."
_ADVICE = {
    **dict.fromkeys(("%B", "%b", "%h"), _NAME_OF_A_MONTH),
    **dict.fromkeys(("%A", "%a"), _NAME_OF_A_DAY),
    **dict.fromkeys(("%-", "%#"), _WITHOUT_ZEROS),
    "%y": _SHORT_YEAR,
}
_HAS_ZEROS = (
    "strftime({form!r}, ...) writes its numbers with all their digits, as in {example!r}, so it "
    "never gives {text}. Write {better}."
)
_PART = re.compile(r"%.?|[^%]+", re.DOTALL)
_A_DAY = "2026-01-02"


def find_wrong_forms(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if ``strftime`` gives no value, or never the one that is asked for.

    Args:
        db: The database with the tables.
        finding: The question.
        limit: Limits how long the second answer can take.

    Raises:
        sqlite3.Error: If one of the answers takes too long.
    """
    sql = finding.sql
    dates = read_written_dates(sql)
    for date in dates:
        for part in _PART.findall(date.form):
            if part[0] == "%" and not _write(db, part):
                day = "..." if "," in date.value else date.value
                advice = _ADVICE.get(part, _IN_GENERAL).replace("{day}", day)
                return _IS_UNKNOWN.format(part=part, advice=advice)
    short = {} if IS_RANDOM.search(sql) else dict(_find_short_numbers(db, finding, dates))
    if not short:
        return ""
    better, done = "", 0
    for (start, end), (_form, text) in sorted(short.items()):
        better += f"{sql[done:start]}'{text}'"
        done = end
    limit()
    rows = show_rows(db.execute(sql)), show_rows(db.execute(better + sql[done:]))
    if are_same(*rows, is_ordered="order by" in sql.lower()):
        return ""
    texts = {sql[start:end]: better for (start, end), (_form, better) in sorted(short.items())}
    form = min(short.items())[1][0]
    return _HAS_ZEROS.format(
        form=form,
        example=_write(db, form),
        text=next(iter(texts)),
        better=" and ".join(f"{better!r} in place of {text}" for text, better in texts.items()),
    )


def _write(db: sqlite3.Connection, form: str) -> str:
    """Return a day in a form, or an empty text if SQLite doesn't know the form."""
    (text,) = db.execute("SELECT strftime(?, ?)", (form, _A_DAY)).fetchone()
    return text or ""


def _find_short_numbers(
    db: sqlite3.Connection, finding: Finding, dates: list[WrittenDate]
) -> Iterator[tuple[tuple[int, int], tuple[str, str]]]:
    """Yield the place of each text without the zeros of its form, with the form and a better text.

    That is ``'1'`` in ``strftime('%m', day) IN ('1', '02')``.
    """
    sql = finding.sql
    names = {column.name.lower() for table in finding.used_tables for column in table.columns}
    for group in find_comparisons(sql):
        forms = [
            date.form
            for start, end in group
            for date in dates
            if date.found.span() == (start, end)
            or (
                unquote(sql[start:end].rpartition(".")[2]).lower() == date.name != ""
                and date.is_meant_at(start, names)
            )
        ]
        for start, end in group if len(set(forms)) == 1 else ():
            text = sql[start + 1 : end - 1]
            if sql[start] == "'" and (better := _add_zeros(db, forms[0], text)):
                yield (start, end), (forms[0], better)


def _add_zeros(db: sqlite3.Connection, form: str, text: str) -> str:
    """Return ``2026-01`` for ``2026-1``, or an empty text if it isn't a short text of a form.

    In ``%Y%m``, nothing tells where the month begins.
    """
    parts = [(part, _write(db, part)) for part in _PART.findall(form)]
    if any(one[1].isdecimal() and other[1].isdecimal() for one, other in pairwise(parts)):
        return ""
    pattern = "".join("([0-9]+)" if shown.isdecimal() else re.escape(shown) for _, shown in parts)
    if not (found := re.fullmatch(pattern, text)):
        return ""
    numbers = iter(found.groups())
    better = "".join(
        next(numbers).zfill(len(shown)) if shown.isdecimal() else shown for _, shown in parts
    )
    return better if better != text else ""
