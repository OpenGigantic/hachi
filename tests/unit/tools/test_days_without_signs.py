"""BB-1110: a day such as 20250110 was below every date such as 2025-01-05."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_BILLS = "bill,day,due\nA,20250110,2025-01-05\nB,20250102,2025-01-09\n"
_GERMAN = "bill;day;due\nA;20250110;05.01.2025\nB;20250102;09.01.2025\n"
_WITH_A_WORD = "bill,day\nA,20250110\nB,20250102\nC,TBD\n"
_ORDERS = "id,order_no,day\n1,20250110,2025-01-05\n2,10002345,2025-01-09\n3,20259999,2025-01-02\n"


@pytest.mark.parametrize(
    ("condition", "advice", "better", "rows"),
    [
        ("day > '2025-01-05'", "to_date(day)", "to_date(day) > '2025-01-05'", "A"),
        ("day < '2025-01-05'", "to_date(day)", "to_date(day) < '2025-01-05'", "B"),
        ("'2025-01-05' < day", "to_date(day)", "'2025-01-05' < to_date(day)", "A"),
        ("day > due", "to_date(day)", "to_date(day) > due", "A"),
        ("day >= date('2025-01-05')", "to_date(day)", "to_date(day) >= date('2025-01-05')", "A"),
        (
            "day BETWEEN '2025-01-01' AND '2025-01-05'",
            "to_date(day)",
            "to_date(day) BETWEEN '2025-01-01' AND '2025-01-05'",
            "B",
        ),
        ("day IN ('2025-01-02')", "to_date(day)", "to_date(day) IN ('2025-01-02')", "B"),
        ("day LIKE '2025-01-1%'", "to_date(day)", "to_date(day) LIKE '2025-01-1%'", "A"),
        ("day >= '2025-01'", "to_date(day)", "to_date(day) >= '2025-01'", "A / B"),
        (
            "day > '05.01.2025'",
            "'2025-01-05' instead of '05.01.2025'",
            "to_date(day) > '2025-01-05'",
            "A",
        ),
        (
            "day > '1/5/2025'",
            "'2025-05-01' or '2025-01-05' instead of '1/5/2025'",
            "to_date(day) > '2025-01-05'",
            "A",
        ),
        ("due >= 20250106", "'2025-01-06' instead of 20250106", "due >= '2025-01-06'", "B"),
        ("due >= '20250106'", "'2025-01-06' instead of '20250106'", "due >= '2025-01-06'", "B"),
        ("bill = 'A' AND day > due", "to_date(day)", "bill = 'A' AND to_date(day) > due", "A"),
    ],
)
def test_a_day_without_signs_is_compared_as_a_date(
    ask: Ask, condition: str, advice: str, better: str, rows: str
) -> None:
    refused = ask(_BILLS, f"SELECT bill FROM data WHERE {condition}")

    assert "SQLite can't compare the day" in refused
    assert advice in refused
    assert ask(_BILLS, f"SELECT bill FROM data WHERE {better}") == rows


def test_both_columns_can_need_to_date(ask: Ask) -> None:
    refused = ask(_GERMAN, "SELECT bill FROM data WHERE day > due")

    assert "to_date(day), which is '2025-01-10' for '20250110'" in refused
    assert "to_date(due), which is '2025-01-05' for '05.01.2025'" in refused
    assert ask(_GERMAN, "SELECT bill FROM data WHERE to_date(day) > to_date(due)") == "A"


def test_a_word_among_the_days_changes_nothing(ask: Ask) -> None:
    """The advice was to_number(day), which is refused beside a date, too."""
    refused = ask(_WITH_A_WORD, "SELECT bill FROM data WHERE day > '2025-01-05'")

    assert "Use to_date(day), which is '2025-01-10'" in refused


def test_a_day_with_another_name_is_found(ask: Ask) -> None:
    inner = "WITH t AS (SELECT bill, day AS d FROM data) SELECT bill FROM t WHERE"

    assert "Use to_date(d)" in ask(_BILLS, f"{inner} d > '2025-01-05'")
    assert ask(_BILLS, f"{inner} to_date(d) > '2025-01-05'") == "A"


@pytest.mark.parametrize(
    ("table", "condition", "rows"),
    [
        (_BILLS, "day >= '20250105'", "A"),
        (_BILLS, "day >= 20250105", "A"),
        (_BILLS, "day LIKE '202501%'", "A / B"),
        (_BILLS, "day - 20250101 > 5", "A"),
        (_BILLS, "CURRENT_DATE > day", "A / B"),
        (_ORDERS, "order_no > 20250000", "1 / 3"),
        (_ORDERS, "order_no = '20250110' AND day >= '2025-01-05'", "1"),
        (_ORDERS, "order_no = 20250110 OR day = '2025-01-02'", "1 / 3"),
        (_ORDERS, "order_no <> day", "1 / 2 / 3"),
        (_ORDERS, "order_no BETWEEN 10000000 AND 20250110", "1 / 2"),
    ],
)
def test_numbers_with_eight_digits_stay_numbers(
    ask: Ask, table: str, condition: str, rows: str
) -> None:
    name = table.partition(",")[0]

    assert ask(table, f"SELECT {name} FROM data WHERE {condition}") == rows


def test_an_answer_that_is_right_anyway_is_given(ask: Ask) -> None:
    assert ask(_BILLS, "SELECT COUNT(*) FROM data WHERE day > '2026-01-05'") == "0"
