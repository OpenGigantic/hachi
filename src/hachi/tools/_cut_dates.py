"""Find questions that take dates apart as texts, and get something else than they look for.

``date LIKE '03/%'`` finds March only if the month is in front, and ``substr(date, 6, 2)`` gives the
month only of dates such as ``2026-03-07``. So what a question cuts out has to be the same part of
each date in the column.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import product
from typing import TYPE_CHECKING

from hachi.tools._date_forms import DAY_FIRST, MONTH_FIRST, find_month
from hachi.tools._file_table import quote, show_name
from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._select_items import read_new_names, unquote

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator, Sequence

    from hachi.tools._date_forms import Order
    from hachi.tools._dates import DateReader
    from hachi.tools._file_table import Column
    from hachi.tools._table_questions import Finding

    Row = tuple[str | int | None, ...]

_NAME = r'(?:[\w]+\s*\.\s*)?(?P<name>"[^"]+"|\[[^\]]+\]|`[^`]+`|[^\W\d]\w*)'
_CALL = re.compile(
    rf"\b(?P<function>substr|substring|split_part)\s*\(\s*{_NAME}\s*,"
    r"(?P<rest>(?:\s*(?:-?[0-9]+|'(?:[^']|'')*')\s*,?)+)\)",
    re.IGNORECASE,
)
_PART = re.compile(r"[0-9]+|[^\W\d_]{3,}")
_YEAR, _SHORT_YEAR, _MONTH, _DAY = "year", "short year", "month", "day"
_YEAR_AND_MONTH = "year and month"
_FIELDS = (_YEAR, _MONTH, _DAY, "hour", "minute", "second")
_PARTS_OF_A_DAY = frozenset({_YEAR, _SHORT_YEAR, _MONTH, _DAY, _YEAR_AND_MONTH})
_WHOLE_YEAR = 4  # Digits. Beside them, 202603 has six.
_CENTURIES = (19, 20)
_MOST_PARTS = 3
_ADVICE = (
    " Use strftime('%Y-%m', to_date({name})) = '2026-03' to find a month. '%m' alone gives the "
    "month, '%Y' the year, and '%d' the day. To go by the letters, use CAST({name} AS TEXT)."
)
_IS_OPEN = "{cell!r} can be two days, and that changes the answer here."


@dataclass(frozen=True, slots=True)
class _Date:
    """A cell with a date.

    Attributes:
        cell: Its text.
        day: The same as ``2026-02-28`` or ``2026-02-28 14:30``.
        fields: The number of its year, its month, and so on.
        cuts: What each cut of the question gives for it.
    """

    cell: str
    day: str
    fields: dict[str, int]
    cuts: tuple[str | int | None, ...]


@dataclass(frozen=True, slots=True)
class _Cuts:
    """How a question takes a column apart.

    Attributes:
        calls: Each call such as ``substr(due, 6, 2)``, with ``{}`` for the column.
        patterns: Each pattern with its operator, such as ``LIKE`` and ``2026-03%``.
        numbers: Each number that a call is compared with, as it is written, behind the function.
    """

    calls: tuple[str, ...]
    patterns: tuple[tuple[str, str], ...]
    numbers: tuple[tuple[str, str], ...]


def find_cut_dates(
    db: sqlite3.Connection, _: sqlite3.Connection, finding: Finding, limit: Callable[[], object]
) -> str:
    """Return what to change if a part of the dates isn't what the question takes it for.

    Args:
        db: The database with the tables.
        _: Another one, which this doesn't need.
        finding: The question.
        limit: Limits how long the database can work.

    Raises:
        sqlite3.Error: If it takes too long.
    """
    new = read_new_names(finding.sql)
    for table in finding.used_tables:
        for column in table.columns:
            name = column.name.lower()
            names = {given for given, meaning in new.items() if meaning.column == name}
            names |= {name} - new.keys()
            cuts = _find_cuts(finding.sql, names) if column.is_date else None
            if not cuts:
                continue
            limit()
            orders = (DAY_FIRST, MONTH_FIRST) if column.dates.is_open else (None,)
            rows = db.execute(*_ask_for_cuts(table.name, column, cuts)).fetchall()
            mistakes = [
                _find_mistake(cuts, _read_dates(rows, finding.dates, order)) for order in orders
            ]
            if any(mistakes):
                return _explain(column, mistakes)
    return ""


def _read_dates(rows: Sequence[Row], dates: DateReader, order: Order | None) -> list[_Date]:
    """Return the cells with a date, each with what the question cuts out of it."""
    days = ((row, dates.find_date(str(row[0] or ""), order)) for row in rows)
    return [_Date(str(row[0]), day, _read_fields(day), tuple(row[1:])) for row, day in days if day]


def _find_cuts(sql: str, names: set[str]) -> _Cuts | None:
    """Return how a question takes a column apart that has one of these names, or None."""
    calls = {
        f"{found['function']}({{}},{found['rest']})": None
        for found in _CALL.finditer(sql)
        if unquote(found["name"].lower()) in names
    }
    texts = [each for each in read_quoted_texts(sql) if each.name in names]
    patterns = [
        (each.before.upper(), each.text)
        for each in texts
        if each.before in ("like", "glob") and not each.function
    ]
    numbers = [
        (each.function, each.text)
        for each in texts
        if each.text.isdecimal() and each.inside != each.function
    ]
    if not calls and not patterns:
        return None
    return _Cuts(tuple(calls), tuple(dict.fromkeys(patterns)), tuple(dict.fromkeys(numbers)))


def _ask_for_cuts(table: str, column: Column, cuts: _Cuts) -> tuple[str, list[str]]:
    """Return the question for each cell of a column with all that is cut out of it."""
    name = quote(column.name)
    items = [name, *(call.replace("{}", name, 1) for call in cuts.calls)]
    items += [f"{name} {operator} ?" for operator, _ in cuts.patterns]
    sql = f"SELECT DISTINCT {', '.join(items)} FROM {quote(table)}"  # noqa: S608 (quoted)
    return sql, [pattern for _, pattern in cuts.patterns]


def _read_fields(day: str) -> dict[str, int]:
    fields = dict(zip(_FIELDS, map(int, re.findall(r"[0-9]+", day)), strict=False))
    fields[_SHORT_YEAR] = fields[_YEAR] % 100
    fields[_YEAR_AND_MONTH] = fields[_YEAR] * 100 + fields[_MONTH]
    return fields


def _find_mistake(cuts: _Cuts, dates: Sequence[_Date]) -> str:
    """Return a sentence about the first cut that isn't one part of all dates, or nothing."""
    if not dates:
        return ""
    of_days = []
    for place, call in enumerate(cuts.calls):
        meanings = _find_meanings(place, dates)
        if isinstance(meanings, _Date):
            return _compare(call, place, dates[0], meanings)
        if mistake := _find_other_writing(cuts, place, dates):
            return mistake
        if meanings == [{_DAY}]:
            of_days.append(f"{call} is the day: {dates[0].cuts[place]!r} for {_show(dates[0])}.")
    if mistake := _find_wrong_pattern(cuts, dates):
        return mistake
    # A question that takes nothing but the day mostly wants the month.
    return of_days[0] if of_days and len(of_days) == len(cuts.calls) else ""


def _find_other_writing(cuts: _Cuts, place: int, dates: Sequence[_Date]) -> str:
    """Return a sentence about a number such as ``'03'`` for a month that is written ``3``."""
    call = cuts.calls[place]
    written = {str(date.cuts[place]) for date in dates}
    for function, text in cuts.numbers:
        if text in written or not call.lower().startswith(f"{function}("):
            continue
        for date in dates:
            if [number for _, number in _read_parts(str(date.cuts[place]))] == [int(text)]:
                return f"{call} is {date.cuts[place]!r} for {_show(date)}, and never {text!r}."
    return ""


def _find_meanings(place: int, dates: Sequence[_Date]) -> list[set[str]] | _Date:
    """Return what the numbers in a cut can be, or the first date for which they are nothing."""
    meanings = [set(_name_part(part)) for part in _read_parts(str(dates[0].cuts[place] or ""))]
    for date in dates:
        cut = str(date.cuts[place] or "")
        parts = _read_parts(cut)
        for index, (part, names) in enumerate(zip(parts, meanings, strict=False)):
            meanings[index] = names & {
                name for name in _name_part(part) if date.fields.get(name) == part[1]
            }
        if not cut or len(parts) != len(meanings) or not all(meanings):
            return date
    return meanings


def _compare(call: str, place: int, first: _Date, date: _Date) -> str:
    """Return what a call gives for two dates, or for one if that is already no part of it."""
    shown = f"{call} is {first.cuts[place] or ''!r} for {_show(first)}"
    other = "" if date is first else f", but {date.cuts[place] or ''!r} for {_show(date)}"
    return f"{shown}{other}."


def _show(date: _Date) -> str:
    return repr(date.cell) if date.cell == date.day else f"{date.cell!r}, which is {date.day}"


def _read_parts(text: str) -> list[tuple[str, int]]:
    """Return the numbers and the names of months in a text, each as it is and as a number."""
    found = _PART.findall(text)
    parts = [(part, int(part) if part.isdecimal() else find_month(part)) for part in found]
    return [part for part in parts if part[1] or part[0].isdecimal()]


def _name_part(part: tuple[str, int]) -> Sequence[str]:
    """Return which parts of a date it can be, by how it is written."""
    if not part[0].isdecimal():
        return (_MONTH,)
    if len(part[0]) >= _WHOLE_YEAR:
        return (_YEAR,) if len(part[0]) == _WHOLE_YEAR else (_YEAR_AND_MONTH,)
    return (_MONTH, _DAY, _SHORT_YEAR, "hour", "minute", "second")


def _find_wrong_pattern(cuts: _Cuts, dates: Sequence[_Date]) -> str:
    """Return a sentence about a pattern that doesn't find all dates of a month or a year."""
    found: dict[tuple[int, ...], set[int]] = defaultdict(set)
    shown: dict[tuple[int, ...], tuple[str, list[tuple[str, int]]]] = {}
    for place, (operator, pattern) in enumerate(cuts.patterns, len(cuts.calls)):
        parts = _read_parts(pattern)
        if not parts or _is_about_the_form(pattern, parts):
            continue
        key = tuple(sorted(number for _, number in parts))  # The same month in another form.
        found[key] |= {number for number, date in enumerate(dates) if date.cuts[place]}
        shown.setdefault(key, (f"{{}} {operator} {pattern!r}", parts))
    for key, (text, parts) in shown.items():
        meant = [each for each in _find_meant(parts, dates) if each]
        if found[key] in (meant or [set()]):
            continue
        best = max(meant or [set()], key=lambda each: len(each & found[key]))
        if missed := best - found[key]:
            return f"{text} doesn't find {_show(dates[min(missed)])}."
        return f"{text} finds {_show(dates[min(found[key] - best)])}, too."
    return ""


def _is_about_the_form(pattern: str, parts: Sequence[tuple[str, int]]) -> bool:
    """Return whether a pattern looks for a time, or for a way to write dates, such as ``20%``."""
    text, number = parts[0]
    is_begin = len(parts) == 1 and (len(text) == 1 or number in _CENTURIES)
    has_piece = any(len(part) == _WHOLE_YEAR - 1 and part.isdecimal() for part, _ in parts)
    return is_begin or has_piece or ":" in pattern or "[" in pattern or len(parts) > _MOST_PARTS


def _find_meant(parts: Sequence[tuple[str, int]], dates: Sequence[_Date]) -> Iterator[set[int]]:
    """Yield the dates that a pattern can mean: those of a day, a month, or a year.

    The third day of any month is nothing that people look for like that.
    """
    for names in product(*map(_name_part, parts)):
        is_day = _DAY in names and _MONTH not in names
        if is_day or len(set(names)) < len(names) or not _PARTS_OF_A_DAY.issuperset(names):
            continue
        wanted = {name: number for name, (_, number) in zip(names, parts, strict=True)}
        yield {
            number
            for number, date in enumerate(dates)
            if all(date.fields.get(name) == value for name, value in wanted.items())
        }


def _explain(column: Column, mistakes: Sequence[str]) -> str:
    """Return the mistake with an advice, by what is wrong for each way to read the dates."""
    name = show_name(column.name)
    first = next(filter(None, mistakes))
    if not all(mistakes):  # The cut is right if the day comes first, or only if the month does.
        first = _IS_OPEN.format(cell=column.dates.opened)
    advice = _ADVICE.replace("{name}", name)
    if column.dates.is_open:
        advice += f" In place of to_date({name}), write {column.dates.advise(name)}."
    return first.replace("{}", name) + advice
