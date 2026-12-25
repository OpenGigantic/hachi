"""BB-1030: from January 5 to January 26 it was 0 days."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_ISO = "id,opened,closed,days\n1,2026-01-05,2026-01-26,7\n2,2026-02-10,2026-03-02,30\n"
_GERMAN = "id;opened;closed;days\n1;05.01.2026;26.01.2026;7\n2;10.02.2026;02.03.2026;30\n"
_NAMED = "id,opened,closed,days\n1,5 Jan 2026,26 Jan 2026,7\n2,10 Feb 2026,2 Mar 2026,30\n"
_PEOPLE = "id,born,hired,Start,End\n1,1980-05-06,2010-02-01,08:15,16:45\n"


@pytest.mark.parametrize(
    ("table", "calculation", "advice", "days"),
    [
        (_ISO, "closed - opened", "julianday(closed) - julianday(opened)", "21 / 20"),
        (
            _GERMAN,
            "closed - opened",
            "julianday(to_date(closed)) - julianday(to_date(opened))",
            "21 / 20",
        ),
        (
            _GERMAN,
            "to_date(closed) - to_date(opened)",
            "julianday(to_date(closed)) - julianday(to_date(opened))",
            "21 / 20",
        ),
        (
            _NAMED,
            "date(closed) - date(opened)",
            "julianday(to_date(closed)) - julianday(to_date(opened))",
            "21 / 20",
        ),
        (_ISO, "opened + 14", "date(opened, '+14 days')", "2026-01-19 / 2026-02-24"),
        (_ISO, "opened - 14", "date(opened, '-14 days')", "2025-12-22 / 2026-01-27"),
        (_ISO, "opened + days", "date(opened, days || ' days')", "2026-01-12 / 2026-03-12"),
        (_ISO, "opened - days", "date(opened, -(days) || ' days')", "2025-12-29 / 2026-01-11"),
        (_GERMAN, "opened + 14", "date(to_date(opened), '+14 days')", "2026-01-19 / 2026-02-24"),
        (_ISO, "AVG(opened)", "date(avg(julianday(opened)))", "2026-01-23"),
        (
            _ISO,
            "MAX(closed) - MIN(opened)",
            "julianday(MAX(closed)) - julianday(MIN(opened))",
            "56",
        ),
        (
            _PEOPLE,
            "time(End) - time(Start)",
            "(strftime('%s', time(End)) - strftime('%s', time(Start))) / 3600.0",
            "8.5",
        ),
    ],
)
def test_the_advice_gives_the_days(
    ask: Ask, table: str, calculation: str, advice: str, days: str
) -> None:
    assert f"use {advice}" in ask(table, f"SELECT {calculation} FROM data")
    assert ask(table, f"SELECT {advice} FROM data") == days


@pytest.mark.parametrize(
    "question",
    [
        "SELECT id FROM data WHERE closed - opened > 10",
        "SELECT AVG(closed - opened) FROM data",
        "WITH t AS (SELECT opened AS a, closed AS b FROM data) SELECT b - a FROM t",
        "SELECT closed - LAG(closed) OVER (ORDER BY id) FROM data",
        "SELECT CASE WHEN closed - opened > 7 THEN 'late' ELSE 'ok' END FROM data",
    ],
)
def test_dates_are_found_everywhere(ask: Ask, question: str) -> None:
    refused = ask(_ISO, question)

    assert "SQLite calculates with the first number of a date or time, here 2026" in refused
    assert "For the days between two dates, use julianday(" in refused


def test_months_and_the_last_day_first(ask: Ask) -> None:
    months = "SELECT strftime('%Y-%m', hired) - strftime('%Y-%m', born) FROM data"

    assert "strftime('%Y', date) * 12 + strftime('%m', date)" in ask(_PEOPLE, months)
    assert "use ORDER BY opened DESC" in ask(_ISO, "SELECT id FROM data ORDER BY -opened")


@pytest.mark.parametrize(
    ("calculation", "rows"),
    [
        ("2026 - born", "46"),
        ("strftime('%Y', '2026-05-01') - born", "46"),
        ("strftime('%Y', hired) - strftime('%Y', born)", "30"),
        ("CAST(hired AS INTEGER) - CAST(born AS INTEGER)", "30"),
        ("born + 0", "1980"),
        ("+born", "1980-05-06"),
        ("julianday(hired) - julianday(born)", "10863"),
        ("strftime('%m', hired) - 1", "1"),
        ("substr(born, 1, 4) - 1900", "80"),
        ("to_number(End) - to_number(Start)", "8.5"),
        ("ROUND((julianday(End) - julianday(Start)) * 24, 2)", "8.5"),
        ("id * 2 - 1", "1"),
    ],
)
def test_other_calculations_are_answered(ask: Ask, calculation: str, rows: str) -> None:
    assert ask(_PEOPLE, f"SELECT {calculation} FROM data") == rows


def test_an_age_needs_a_date_that_begins_with_its_year(ask: Ask) -> None:
    refused = ask(_GERMAN, "SELECT 2030 - opened FROM data")

    assert "strftime('%Y', to_date(opened)) is its year" in refused
    assert ask(_GERMAN, "SELECT 2030 - strftime('%Y', to_date(opened)) FROM data") == "4 / 4"
