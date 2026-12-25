"""Ask a question about today twice at the same moment, so that both answers can be compared."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.tools._quoted_texts import read_quoted_texts
from hachi.tools._select_items import WORD

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime

_READS_A_TIME = frozenset({"date", "time", "datetime", "julianday", "unixepoch"})
_NAMES = {
    "current_date": "%Y-%m-%d",
    "current_time": "%H:%M:%S",
    "current_timestamp": "%Y-%m-%d %H:%M:%S",
}


def stop_the_clock(sql: str, now: datetime) -> str:
    """Return a question that takes *now* wherever it asks SQLite for the time.

    Args:
        sql: The question.
        now: The time in UTC, as SQLite gives it.
    """
    parts, done = [], 0
    for first, last, text in sorted(_find_clocks(sql, now)):
        parts += [sql[done:first], text]
        done = last
    return "".join([*parts, sql[done:]])


def name_the_clock(text: str, now: datetime) -> str:
    """Return a text about such a question, with ``'now'`` for the time that it took."""
    return text.replace(_write_moment(now), "'now'")


def _write_moment(now: datetime) -> str:
    return f"'{now:%Y-%m-%d %H:%M:%S.%f}'"


def _find_clocks(sql: str, now: datetime) -> Iterator[tuple[int, int, str]]:
    """Yield where a question asks for the time, and what to write there."""
    moment = _write_moment(now)
    for each in read_quoted_texts(sql):
        reads_a_time = each.inside in _READS_A_TIME or each.inside in ("strftime", "timediff")
        if reads_a_time and each.text.lower() == "now":
            yield *each.found.span(), moment
        elif each.inside == "strftime" and (each.before, each.after) == ("(", ")"):
            yield each.found.end(), each.found.end(), f", {moment}"
    words = [each for each in WORD.finditer(sql) if not each[0].startswith(("--", "/*"))]
    names = ["", *(each[0].lower() for each in words)]
    for place, found in enumerate(words, 1):
        if names[place] in _NAMES and names[place - 1] != ".":
            yield *found.span(), f"'{now:{_NAMES[names[place]]}}'"
        elif names[place - 1 : place + 1] == ["(", ")"] and names[place - 2] in _READS_A_TIME:
            yield found.start(), found.start(), moment
