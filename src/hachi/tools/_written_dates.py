"""Dates that a question writes in another form, as in ``strftime('%d.%m.%Y', due) AS day``.

They are texts, and only a form that begins with the year has the order of the days.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from hachi.tools._amount_conditions import write_pattern
from hachi.tools._select_items import find_ordered_items, unquote

if TYPE_CHECKING:
    from collections.abc import Collection

_IS_OUT_OF_ORDER = (
    "strftime({form!r}, ...) gives texts, and SQLite sorts and compares them letter by letter, so "
    "{earlier!r} comes after {later!r}. Show them, but sort and compare by date({value})."
)
_EARLIER, _LATER = datetime(2024, 12, 24, tzinfo=UTC), datetime(2025, 4, 2, tzinfo=UTC)
_IN_BRACKETS = r"(?:[^()]|\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\))*"
_CALL = re.compile(
    rf"\bstrftime\s*\(\s*'(?P<form>[^']*)'\s*,\s*(?P<value>{_IN_BRACKETS})\)", re.IGNORECASE
)
_NEW_NAME = re.compile(r"\s+as\s+(\w+|\"[^\"]+\"|`[^`]+`|\[[^\]]+\])", re.IGNORECASE)
_ENDS_WITH_THE_YEAR = re.compile(r"[^%]*%[^Yy].*%[Yy]", re.DOTALL)
_IS_SORTED = re.compile(
    r"(?:(?<!<)[<>]=?|\b(?:min|max)\s*\(|\border\s+by\b(?:[^()]*,)?)\s*(?:\w+\.)?$", re.IGNORECASE
)
_IS_COMPARED = re.compile(r"\s*(?:<(?!>)|>|(?:not\s+)?between\b)", re.IGNORECASE)
_TEXTS = re.compile(r"'(?:[^']|'')*'")


@dataclass(frozen=True, slots=True)
class WrittenDate:
    """A date in the form that a question gives it.

    Attributes:
        form: The form, such as ``%d.%m.%Y``.
        value: What is written in it, such as ``to_date(due)``.
        name: The new name in lower case, or empty.
        found: Where it is.
    """

    form: str
    value: str
    name: str
    found: re.Match[str]

    def is_meant_at(self, place: int, columns: Collection[str]) -> bool:
        """Return whether the name stands for the written date at a place in the question.

        Beside ``strftime('%d.%m.%Y', due) AS due``, a condition of the same ``SELECT`` is about the
        column. Outside of its brackets, it is about the new name.
        """
        if self.name not in columns:
            return True
        depth = 0
        for sign in _TEXTS.sub("", self.found.string[self.found.end() : place]):
            depth += (sign == "(") - (sign == ")")
            if depth < 0:
                return True
        return False


def read_written_dates(sql: str) -> list[WrittenDate]:
    """Return the dates to which a question gives a form."""
    dates = []
    for call in _CALL.finditer(sql):
        name = _NEW_NAME.match(sql, call.end())
        new_name = unquote(name[1]).lower() if name else ""
        dates.append(WrittenDate(call["form"], call["value"].strip(), new_name, call))
    return dates


def find_dates_out_of_order(sql: str, columns: Collection[str]) -> str:
    """Return what to change if a question sorts dates that it has written as ``20.03.2025``.

    Args:
        sql: The question.
        columns: The names of the columns in its tables, in lower case.
    """
    starts = {start for start, _ in find_ordered_items(sql).values()}
    for each in read_written_dates(sql):
        if not _ENDS_WITH_THE_YEAR.match(each.form):
            continue
        is_sorted = each.found.start() in starts or is_put_in_order(sql, *each.found.span())
        if is_sorted or (each.name and _sorts_by_name(sql, each, columns)):
            earlier, later = (day.strftime(each.form) for day in (_EARLIER, _LATER))
            return _IS_OUT_OF_ORDER.format(
                form=each.form, earlier=earlier, later=later, value=each.value
            )
    return ""


def _sorts_by_name(sql: str, date: WrittenDate, columns: Collection[str]) -> bool:
    code = _TEXTS.sub(lambda text: "_" * len(text[0]), sql)
    return any(
        is_put_in_order(code, *found.span()) and date.is_meant_at(found.start(), columns)
        for found in re.finditer(write_pattern(date.name), code, re.IGNORECASE)
    )


def is_put_in_order(sql: str, start: int, end: int) -> bool:
    """Return whether the order matters for what is at a place in a question."""
    return bool(_IS_SORTED.search(sql[:start]) or _IS_COMPARED.match(sql, end))
