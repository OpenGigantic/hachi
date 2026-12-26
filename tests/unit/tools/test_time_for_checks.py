"""BB-1128: checks took up to ten times as long as the question, and some refused it for that."""

from __future__ import annotations

import itertools

import pytest

from hachi.tools import _table_questions
from hachi.tools._table_questions import QueryError, Source, ask

_SECONDS_FOR_A_STEP = 0.001


class _Clock:
    """Moves on by the same time whenever it is asked, which SQLite does in each piece of work."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        self.seconds += _SECONDS_FOR_A_STEP
        return self.seconds


def _write(rows: int) -> str:
    """Return a table in which the weeks and the item numbers aren't sorted by their letters."""
    days = (f"2025-{month:02}-{day:02}" for month in range(1, 13) for day in range(1, 29))
    lines = (
        f"{number},Week {number % 14 + 1},A{number},{day},{day.replace('-', '')},"
        f"{number % 9 + 1} kg"
        for number, day in zip(range(rows), itertools.cycle(days), strict=False)
    )
    return "\n".join(["id,week,item,day,closed,weight", *lines]) + "\n"


def _measure(monkeypatch: pytest.MonkeyPatch, sql: str, rows: int, *, has_checks: bool) -> float:
    """Return how long a question takes on the clock that goes by the work."""
    clock = _Clock()
    with monkeypatch.context() as patch:
        patch.setattr(_table_questions, "monotonic", clock)
        if not has_checks:
            patch.setattr(_table_questions, "CHECKS", ())
        ask(Source(_write(rows), "csv"), sql)
    return clock.seconds


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM data a JOIN data b ON a.week < b.week AND a.id > b.id",
        "SELECT COUNT(*) FROM data a JOIN data b ON a.day <= b.day",
        "SELECT COUNT(*) FROM data a JOIN data b ON a.day < b.day AND a.item < b.item",
    ],
)
def test_a_check_that_no_column_needs_does_not_run(
    monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    alone = _measure(monkeypatch, sql, 300, has_checks=False)

    assert _measure(monkeypatch, sql, 300, has_checks=True) < 1.2 * alone


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM data a JOIN data b ON a.id < b.id WHERE a.week > 'Week 5'",
        "SELECT MAX(a.week), MAX(a.item) FROM data a JOIN data b ON a.id < b.id",
        "SELECT MAX(COALESCE(a.weight, '')), MAX(a.week) FROM data a JOIN data b ON a.id < b.id",
    ],
)
def test_all_checks_together_take_no_longer_than_the_question(
    monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    alone = _measure(monkeypatch, sql, 300, has_checks=False)

    assert alone > 1
    assert _measure(monkeypatch, sql, 300, has_checks=True) < 2.3 * alone


@pytest.mark.parametrize("name", ["a.closed", "to_date(a.closed)"])
def test_a_check_makes_a_quick_question_little_slower(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    sql = f"SELECT COUNT(*) FROM data a JOIN data b ON {name} < b.day AND a.id < b.id"
    alone = _measure(monkeypatch, sql, 100, has_checks=False)

    assert 0.5 < alone < 1
    assert _measure(monkeypatch, sql, 100, has_checks=True) < 2.4 * alone


def test_a_check_without_enough_time_says_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    sql = "SELECT MAX(week) FROM data"
    assert "week was compared letter by letter" in ask(Source(_write(20), "csv"), sql)

    monkeypatch.setattr(_table_questions, "LEAST_SECONDS_FOR_CHECKS", 0.0)
    monkeypatch.setattr(_table_questions, "monotonic", _Clock())

    assert ask(Source(_write(20), "csv"), sql).endswith("Week 9\n(1 row)")


def test_a_question_that_takes_too_long_itself_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_table_questions, "monotonic", _Clock())
    sql = "SELECT COUNT(*) FROM data a, data b, data c WHERE a.id < b.id AND b.id < c.id"

    with pytest.raises(QueryError, match="The question took longer than 20 seconds"):
        ask(Source(_write(300), "csv"), sql)
