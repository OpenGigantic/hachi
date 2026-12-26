"""Forms of strftime that SQLite doesn't know, and numbers without the zeros that it writes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_BILLS = "bill,day\nA,2026-01-05\nB,2026-01-20\nC,2026-02-01\n"
_GERMAN = "bill;day\nA;05.01.2026\nB;20.01.2026\nC;01.02.2026\n"


@pytest.mark.parametrize(
    ("form", "advice", "better", "rows"),
    [
        (
            "%B",
            "CASE strftime('%m', day) WHEN '01' THEN 'January' WHEN '02' THEN 'February'",
            "CASE strftime('%m', day) WHEN '01' THEN 'January' WHEN '02' THEN 'February' END",
            "February | 1 / January | 2",
        ),
        (
            "%b %Y",
            "CASE strftime('%m', day) WHEN '01' THEN 'January'",
            "CASE strftime('%m', day) WHEN '01' THEN 'Jan' ELSE 'Feb' END",
            "Feb | 1 / Jan | 2",
        ),
        (
            "%A",
            "CASE strftime('%w', day) WHEN '0' THEN 'Sunday' WHEN '1' THEN 'Monday'",
            "CASE strftime('%w', day) WHEN '0' THEN 'Sunday' WHEN '1' THEN 'Monday' ELSE '' END",
            " | 1 / Monday | 1 / Sunday | 1",
        ),
        ("%y", "substr(strftime('%Y', day), 3)", "substr(strftime('%Y', day), 3)", "26 | 3"),
        (
            "%-m",
            "CAST(strftime('%m', day) AS INTEGER)",
            "CAST(strftime('%m', day) AS INTEGER)",
            "1 | 2 / 2 | 1",
        ),
        ("%Q", "It knows %Y, %m, %d,", "strftime('%m', day)", "01 | 2 / 02 | 1"),
    ],
)
def test_a_form_that_sqlite_does_not_know_is_refused(
    ask: Ask, form: str, advice: str, better: str, rows: str
) -> None:
    """BB-1111: all bills were in one group, which had no name."""
    sql = "SELECT {} AS part, COUNT(*) AS n FROM data GROUP BY part"

    refused = ask(_BILLS, sql.format(f"strftime('{form}', day)"))

    assert f"strftime doesn't know '{form[:2]}', so it gives no value for any date" in refused
    assert advice in refused
    assert ask(_BILLS, sql.format(better)) == rows


def test_the_advice_keeps_to_date(ask: Ask) -> None:
    refused = ask(_GERMAN, "SELECT strftime('%B', to_date(day)) FROM data")

    assert "CASE strftime('%m', to_date(day)) WHEN '01' THEN 'January'" in refused


def test_the_forms_that_sqlite_knows_are_answered(ask: Ask) -> None:
    sql = "SELECT strftime('%d.%m.%Y %H:%M:%S day %j, weekday %w, 100%%', day) FROM data LIMIT 1"

    assert ask(_BILLS, sql) == "05.01.2026 00:00:00 day 005, weekday 1, 100%"


@pytest.mark.parametrize(
    ("condition", "better", "rows"),
    [
        ("strftime('%m', day) = '1'", "strftime('%m', day) = '01'", "2"),
        ("'1' = strftime('%m', day)", "'01' = strftime('%m', day)", "2"),
        ("strftime('%m', day) <> '1'", "strftime('%m', day) <> '01'", "1"),
        ("strftime('%m', day) IN ('1', '2')", "strftime('%m', day) IN ('01', '02')", "3"),
        (
            "strftime('%m', day) BETWEEN '1' AND '2'",
            "strftime('%m', day) BETWEEN '01' AND '02'",
            "3",
        ),
        ("strftime('%d', day) = '5'", "strftime('%d', day) = '05'", "1"),
        ("strftime('%j', day) < '6'", "strftime('%j', day) < '006'", "1"),
        ("strftime('%Y-%m', day) = '2026-1'", "strftime('%Y-%m', day) = '2026-01'", "2"),
        (
            "strftime('%d.%m.%Y', day) = '5.1.2026'",
            "strftime('%d.%m.%Y', day) = '05.01.2026'",
            "1",
        ),
    ],
)
def test_a_month_without_its_zero_is_refused(
    ask: Ask, condition: str, better: str, rows: str
) -> None:
    """BB-1112: no bill was from January."""
    refused = ask(_BILLS, f"SELECT COUNT(*) FROM data WHERE {condition}")

    short = [text for text in condition.split("'")[1::2] if "%" not in text]
    whole = [text for text in better.split("'")[1::2] if "%" not in text]
    pairs = zip(short, whole, strict=True)
    advice = " and ".join(f"'{new}' in place of '{old}'" for old, new in pairs)
    assert f"never gives '{short[0]}'. Write {advice}." in refused
    assert ask(_BILLS, f"SELECT COUNT(*) FROM data WHERE {better}") == rows


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CASE strftime('%m', day) WHEN '1' THEN 'x' ELSE 'y' END FROM data",
        "SELECT strftime('%m', day) AS m, COUNT(*) FROM data GROUP BY m HAVING m = '1'",
        "SELECT bill FROM (SELECT bill, strftime('%m', day) AS m FROM data) t WHERE t.m = '1'",
    ],
)
def test_a_month_without_its_zero_is_found_everywhere(ask: Ask, sql: str) -> None:
    assert "Write '01' in place of '1'." in ask(_BILLS, sql)


@pytest.mark.parametrize(
    ("condition", "rows"),
    [
        ("strftime('%m', day) = '01'", "2"),
        ("strftime('%m', day) IN ('1', '01')", "2"),
        ("strftime('%m', day) = '3'", "0"),
        ("strftime('%Y%m', day) = '202601'", "2"),
        ("strftime('%Y%m%d', day) >= '20260120'", "2"),
        ("strftime('%Y-%m', day) >= '2026-01'", "3"),
        ("strftime('%w', day) = '1'", "1"),
        ("LTRIM(strftime('%m', day), '0') = '1'", "2"),
        ("CAST(strftime('%m', day) AS INTEGER) = '1'", "2"),
        ("CASE WHEN strftime('%m', day) = '01' THEN '1' ELSE '2' END = '1'", "2"),
        ("strftime('%Y', day) = '2026' AND bill > '1'", "3"),
    ],
)
def test_other_conditions_about_a_month_are_answered(ask: Ask, condition: str, rows: str) -> None:
    assert ask(_BILLS, f"SELECT COUNT(*) FROM data WHERE {condition}") == rows
