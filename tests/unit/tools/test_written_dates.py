"""BB-968: a question that writes dates as 20.03.2025 gets texts, which have another order."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_ORDERS = "id,due,n\n1,2025-03-05,10\n2,2025-03-20,20\n3,2025-04-02,30\n4,2024-12-24,40\n"
_GERMAN = "id;due;n\n1;05.03.2025;10\n2;20.03.2025;20\n3;02.04.2025;30\n4;24.12.2024;40\n"
_DAY = "strftime('%d.%m.%Y', due)"
_IN_ORDER = "4 / 1 / 2 / 3"


@pytest.mark.parametrize(
    ("sql", "better"),
    [
        (
            f"SELECT id, {_DAY} AS day FROM data ORDER BY day",
            f"SELECT id FROM (SELECT id, {_DAY} AS day FROM data ORDER BY date(due))",
        ),
        (
            f"SELECT id, {_DAY} AS due FROM data ORDER BY due",
            f"SELECT id FROM (SELECT id, {_DAY} AS due FROM data ORDER BY date(due))",
        ),
        (f"SELECT {_DAY}, id FROM data ORDER BY 1", "SELECT id FROM data ORDER BY date(due)"),
        (f"SELECT id FROM data ORDER BY {_DAY}", "SELECT id FROM data ORDER BY date(due)"),
        (
            "SELECT strftime('%m/%Y', due) AS m, SUM(n) FROM data GROUP BY m ORDER BY m",
            "SELECT MAX(id) FROM data GROUP BY strftime('%m/%Y', due) "
            "ORDER BY strftime('%Y-%m', due)",
        ),
    ],
)
def test_written_dates_are_not_sorted(ask: Ask, sql: str, better: str) -> None:
    """The 24th of December 2024 was the last day, behind the 2nd of April 2025."""
    refused = ask(_ORDERS, sql)

    advice = "strftime('%Y-%m', due)" if "%m/%Y" in sql else "date(due)"
    assert f"sort and compare by {advice}, which gives texts such as '2025-04" in refused
    assert ask(_ORDERS, better) in (_IN_ORDER, "4 / 2 / 3")


@pytest.mark.parametrize(
    "condition",
    [
        "day >= '20.03.2025'",
        "day BETWEEN '20.03.2025' AND '02.04.2025'",
        "'20.03.2025' <= day",
        f"{_DAY} > '19.03.2025'",
    ],
)
def test_written_dates_are_not_compared(ask: Ask, condition: str) -> None:
    refused = ask(_ORDERS, f"SELECT id, {_DAY} AS day FROM data WHERE {condition}")

    assert "'24.12.2024' comes after '02.04.2025'" in refused
    assert ask(_ORDERS, "SELECT id FROM data WHERE date(due) >= '2025-03-20'") == "2 / 3"


_PUT_TOGETHER = [
    "strftime('%d', due) || '.' || strftime('%m', due) || '.' || strftime('%Y', due)",
    "strftime('%d.%m', due) || '.' || strftime('%Y', due)",
    "SUBSTR(due, 9, 2) || '.' || SUBSTR(due, 6, 2) || '.' || SUBSTR(due, 1, 4)",
    "printf('%s/%s/%s', SUBSTR(due, 6, 2), SUBSTR(due, 9, 2), SUBSTR(due, 1, 4))",
]


@pytest.mark.parametrize("day", _PUT_TOGETHER)
def test_dates_that_are_put_together_are_not_sorted(ask: Ask, day: str) -> None:
    refused = ask(_ORDERS, f"SELECT id, {day} AS day FROM data ORDER BY day")

    assert "Show them, but sort and compare by date(due)" in refused
    sql = f"SELECT id FROM (SELECT id, {day} AS day FROM data ORDER BY date(due))"
    assert ask(_ORDERS, sql) == _IN_ORDER


_INNER = f"WITH t AS (SELECT id, {_DAY} AS due FROM data)"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"{_INNER} SELECT id FROM t ORDER BY due", _IN_ORDER),
        (f"{_INNER} SELECT id FROM t ORDER BY date(due)", _IN_ORDER),
        (f"{_INNER} SELECT id FROM t WHERE date(due) > '2025-03-05'", "2 / 3"),
        (f"{_INNER} SELECT id FROM t WHERE due > '2025-03-05'", "2 / 3"),
        (f"WITH t(id, due) AS (SELECT id, {_DAY} FROM data) SELECT id FROM t ORDER BY due", None),
    ],
)
def test_the_advice_for_an_inner_select_is_right(ask: Ask, sql: str, rows: str | None) -> None:
    """The advice was date(due), which is empty for a text such as 20.03.2025."""
    refused = ask(_ORDERS, sql)

    assert "sorted_day, after adding date(due) AS sorted_day to the SELECT" in refused
    if rows:
        inner = sql.replace("AS due FROM", "AS due, date(due) AS sorted_day FROM")
        before, _, after = inner.rpartition("date(due)" if "t ORDER BY date" in sql else "due")
        outer = f"{before}sorted_day{after}".replace("date(sorted_day)", "sorted_day")
        assert ask(_ORDERS, outer) == rows


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT d.id, {_DAY.replace('due', 'd.due')} AS d FROM data d ORDER BY d.due",
        f"WITH t AS (SELECT id, {_DAY} AS due FROM data) "
        "SELECT d.id, t.due FROM t JOIN data d ON d.id = t.id ORDER BY d.due",
    ],
)
def test_the_column_itself_can_be_sorted_beside_a_written_date(ask: Ask, sql: str) -> None:
    assert ask(_ORDERS, sql).startswith("4 | 24.12.2024 / 1 | 05.03.2025 / 2 | 20.03.2025")


def test_the_days_of_two_columns_can_be_sorted(ask: Ask) -> None:
    """SQLite only takes a term that is the same as one behind SELECT."""
    sql = f"SELECT date(due), {_DAY} FROM data UNION SELECT date(due), 'x' FROM data"

    assert ask(_ORDERS, f"{sql} ORDER BY date(due) LIMIT 1") == "2024-12-24 | 24.12.2024"


def test_the_last_written_date_is_not_asked_for(ask: Ask) -> None:
    assert "compare by date(due)" in ask(_ORDERS, f"SELECT MAX({_DAY}) FROM data")


@pytest.mark.parametrize("sign", ["=", ">="])
def test_a_condition_beside_the_new_name_is_about_the_column(ask: Ask, sign: str) -> None:
    """There were no rows, because WHERE never sees the name that SELECT gives."""
    sql = f"SELECT {_DAY} AS due FROM data WHERE due {sign} '20.03.2025'"

    assert "write '2025-03-20' instead of '20.03.2025'" in ask(_ORDERS, sql)
    rows = ask(_ORDERS, sql.replace("20.03.2025", "2025-03-20"))
    assert rows == ("20.03.2025" if sign == "=" else "20.03.2025 / 02.04.2025")


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"SELECT id, {_DAY} AS day FROM data WHERE day = '05.03.2025'", "1 | 05.03.2025"),
        (f"SELECT id, {_DAY} AS day FROM data WHERE day IN ('05.03.2025')", "1 | 05.03.2025"),
        (f"SELECT id FROM (SELECT id, {_DAY} AS due FROM data) WHERE due = '05.03.2025'", "1"),
        (
            f"WITH t AS (SELECT id, {_DAY} AS due FROM data) "
            "SELECT COUNT(*) FROM t WHERE due <> '05.03.2025'",
            "3",
        ),
        (f"SELECT {_DAY} AS day FROM data ORDER BY n DESC LIMIT 1", "24.12.2024"),
        (
            "SELECT strftime('%Y-%m', due) AS m, SUM(n) FROM data WHERE m >= '2025-03' "
            "GROUP BY m ORDER BY m",
            "2025-03 | 30 / 2025-04 | 30",
        ),
        (
            "SELECT strftime('%m', due) AS m, SUM(n) FROM data GROUP BY m ORDER BY m",
            "03 | 30 / 04 | 30 / 12 | 40",
        ),
    ],
)
def test_written_dates_can_be_shown_and_found(ask: Ask, sql: str, rows: str) -> None:
    assert ask(_ORDERS, sql) == rows


def test_the_advice_is_right_for_dates_that_have_that_form_in_the_file(ask: Ask) -> None:
    day = _DAY.replace("due", "to_date(due)")
    refused = ask(_GERMAN, f"SELECT id, {day} AS day FROM data ORDER BY day")

    assert "sort and compare by date(to_date(due))" in refused
    assert ask(_GERMAN, "SELECT id FROM data ORDER BY date(to_date(due))") == _IN_ORDER
