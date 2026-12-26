"""Questions that SQLite answers in another way than people mean them."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_GAMES = "team,won,played\nA,3,4\nB,2,4\nC,1,4\nD,4,4\n"
_PACKS = "item,price,pack\nA,100.00,3\nB,59.90,4\n"
_TIMES = "day,time\n1,2:21\n2,5:37\n3,0:33\n"
_PAID = "id,paid,amount\n1,2026-01-03 09:00,5\n2,2026-01-31 14:30,7\n3,2026-02-02 10:00,9\n"
_PAID_IN_GERMANY = _PAID.replace("2026-01-03", "03.01.2026").replace("2026-01-31", "31.01.2026")
_BILLS = "id,due,amount\n1,2026-01-03,5\n2,2026-01-31,7\n3,2026-02-02,9\n"
_TASKS = "task,done,hours\na,TRUE,3\nb,FALSE,5\nc,TRUE,4\nd,,1\n"
_BILLS_PAID = "bill,paid\n1,yes\n2,no\n3,yes\n"
_YEARS = "day,n\n2024-03-10,10\n2025-04-05,20\n2025-04-20,30\n2026-05-02,40\n"
_MINUTES = (
    "CAST(split_part(time, ':', 1) AS INTEGER) * 60 + CAST(split_part(time, ':', 2) AS INTEGER)"
)


@pytest.mark.parametrize(
    ("table", "sql"),
    [
        (_GAMES, "SELECT team, won / played * 100.0 FROM data"),
        (_GAMES, "SELECT SUM(won) / SUM(played), AVG(won) FROM data"),
        (_GAMES, "SELECT team FROM data WHERE won / played >= 0.5"),
        (_GAMES, "SELECT team FROM data ORDER BY played / won LIMIT 1"),
        (_PACKS, "SELECT item, price / pack * 1.19 FROM data"),
        (_TIMES, f"SELECT SUM({_MINUTES}) / 60 AS hours, SUM({_MINUTES}) FROM data"),
    ],
)
def test_a_division_keeps_its_rest(ask: Ask, table: str, sql: str) -> None:
    """BB-944: the remark about it went away as soon as there was a 1.19 in the question."""
    refused = ask(table, sql)

    assert "A division of two whole numbers drops the rest" in refused
    assert refused.startswith("Error: ")


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_GAMES, "SELECT SUM(won) * 1.0 / SUM(played), AVG(won) FROM data", "0.625 | 2.5"),
        (_GAMES, "SELECT CAST(SUM(played) / SUM(won) AS INTEGER) FROM data", "1"),
        (_GAMES, "SELECT SUM(played) / 4 FROM data", "4"),
        (_GAMES, "SELECT (75 / 60) || ' h ' || (75 % 60) FROM data LIMIT 1", "1 h 15"),
        (_GAMES, "SELECT 1987 / 10 * 10 FROM data LIMIT 1", "1980"),
        (_GAMES, "SELECT (1987 / 10) * 10 FROM data LIMIT 1", "1980"),
        (_PACKS, "SELECT ROUND(SUM(price / pack), 1) FROM data WHERE item = 'B'", "15"),
    ],
)
def test_other_divisions_are_answered(ask: Ask, table: str, sql: str, rows: str) -> None:
    assert ask(table, sql) == rows


@pytest.mark.parametrize(
    "condition",
    [
        "paid BETWEEN '2026-01-01' AND '2026-01-31'",
        "paid >= '2026-01-01' AND paid <= '2026-01-31'",
        "'2026-01-31' >= paid",
        "to_date(paid) <= '2026-01-31'",
    ],
)
def test_the_last_day_is_a_whole_day(ask: Ask, condition: str) -> None:
    """BB-945: a payment in the afternoon of the last day was missing in the sum of the month."""
    table = _PAID_IN_GERMANY if "to_date" in condition else _PAID
    refused = ask(table, f"SELECT SUM(amount) FROM data WHERE {condition}")

    assert "a time such as '2026-01-31 14:30' is after it" in refused
    assert "date(to_date(paid)) <= '2026-01-31'" in refused


def test_the_advice_puts_a_name_with_a_space_in_quotes(ask: Ask) -> None:
    table = _PAID.replace("paid", "paid at")
    refused = ask(table, "SELECT SUM(amount) FROM data WHERE \"paid at\" <= '2026-01-31'")
    advice = "date(to_date(\"paid at\")) <= '2026-01-31'"

    assert advice in refused
    assert ask(table, f"SELECT SUM(amount) FROM data WHERE {advice}") == "12"


def test_after_a_day_is_after_its_end(ask: Ask) -> None:
    refused = ask(_PAID, "SELECT COUNT(*) FROM data WHERE paid > '2026-01-31'")

    assert "a time such as '2026-01-31 14:30' is after it" in refused


@pytest.mark.parametrize(
    ("table", "condition", "rows"),
    [
        (_PAID, "date(to_date(paid)) <= '2026-01-31'", "12"),
        (_PAID_IN_GERMANY, "date(to_date(paid)) <= '2026-01-31'", "12"),
        (_PAID, "date(to_date(paid)) > '2026-01-31'", "9"),
        (_PAID, "paid <= '2026-01-31 00:00'", "5"),
        (_PAID, "paid < '2026-02-01'", "12"),
        (_PAID, "paid >= '2026-01-31'", "16"),
        (_PAID, "paid <= '2026-01-30'", "5"),
        (_PAID, "paid BETWEEN '2026-01-31' AND '2026-02-28'", "16"),
        (_BILLS, "due BETWEEN '2026-01-01' AND '2026-01-31'", "12"),
        (_BILLS, "due > '2026-01-31'", "9"),
    ],
)
def test_other_periods_are_answered(ask: Ask, table: str, condition: str, rows: str) -> None:
    assert ask(table, f"SELECT SUM(amount) FROM data WHERE {condition}") == rows


@pytest.mark.parametrize(
    ("table", "sql", "advice"),
    [
        (_TASKS, "SELECT SUM(hours) FROM data WHERE done = TRUE", "done = 'TRUE'"),
        (_TASKS, "SELECT COUNT(*) FROM data WHERE NOT done", "done = 'TRUE'"),
        (_TASKS, "SELECT COUNT(*) FROM data d WHERE d.done AND hours > 3", "done = 'TRUE'"),
        (_TASKS, "SELECT SUM(CASE WHEN done THEN hours END) FROM data", "done = 'TRUE'"),
        (_TASKS, "SELECT COUNT(*) FROM data WHERE done = 1", "done = 'TRUE'"),
        (_TASKS, "SELECT SUM(done) FROM data", "SUM(done = 'TRUE')"),
        (_TASKS, "WITH t AS (SELECT * FROM data WHERE (done)) SELECT 1 FROM t", "done = 'TRUE'"),
        (_TASKS, "SELECT SUM(IIF(done, hours, 0)) FROM data", "done = 'TRUE'"),
        (_BILLS_PAID, "SELECT COUNT(*) FROM data WHERE paid", "paid = 'yes'"),
        (_BILLS_PAID, "SELECT COUNT(*) FROM data WHERE paid IS FALSE", "paid = 'yes'"),
    ],
)
def test_a_text_is_no_truth_value(ask: Ask, table: str, sql: str, advice: str) -> None:
    """BB-955: no task was done, although the file has TRUE in half of the rows."""
    refused = ask(table, sql)

    assert "SQLite takes no text for true" in refused
    assert advice in refused


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_TASKS, "SELECT SUM(hours) FROM data WHERE done = 'TRUE'", "7"),
        (_TASKS, "SELECT SUM(done = 'TRUE') FROM data", "2"),
        (_TASKS, "SELECT COUNT(*) FROM data WHERE done IS NULL", "1"),
        (_TASKS, "SELECT COUNT(done) FROM data", "3"),
        (_TASKS, "SELECT COUNT(*) FROM data WHERE (done) = 'TRUE'", "2"),
        (_TASKS, "SELECT hours FROM data WHERE (done, hours) IN (SELECT 'TRUE', 3)", "3"),
        (_TASKS, "SELECT hours FROM data WHERE hours > 4 AND done IN ('FALSE')", "5"),
        (_TASKS, "SELECT done FROM data WHERE hours = 3 AND done <> 'FALSE'", "TRUE"),
        (_TASKS.replace("TRUE", "1").replace("FALSE", "0"), "SELECT SUM(done) FROM data", "2"),
        ("room,n\nA,1\n1,2\nB,3\n", "SELECT n FROM data WHERE room = 1", "2"),
    ],
)
def test_other_uses_of_such_a_column_are_answered(
    ask: Ask, table: str, sql: str, rows: str
) -> None:
    assert ask(table, sql) == rows


@pytest.mark.parametrize("sign", ["=", ">=", "<"])
@pytest.mark.parametrize("is_turned", [False, True])
def test_a_calculated_year_is_no_text(ask: Ask, sign: str, *, is_turned: bool) -> None:
    """BB-956: last year had no sales, because a text is never the same as a number."""
    sides = ["strftime('%Y', day)", "strftime('%Y', '2026-06-01') - 1"]
    if is_turned:
        sides.reverse()
    refused = ask(_YEARS, f"SELECT SUM(n) FROM data WHERE {f' {sign} '.join(sides)}")

    assert "Compare CAST(strftime(...) AS INTEGER) instead" in refused


@pytest.mark.parametrize(
    "condition",
    [
        "CAST(strftime('%Y', day) AS INTEGER) = strftime('%Y', '2026-06-01') - 1",
        "strftime('%Y', day) + 0 = strftime('%Y', '2026-06-01') - 1",
        "strftime('%Y', day) = strftime('%Y', '2026-06-01', '-1 year')",
    ],
)
def test_a_year_that_is_a_number_on_both_sides_is_answered(ask: Ask, condition: str) -> None:
    assert ask(_YEARS, f"SELECT SUM(n) FROM data WHERE {condition}") == "50"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (
            "SELECT strftime('%Y-%m', day) AS m, SUM(n) FROM data GROUP BY m HAVING m = '2025-04'",
            "2025-04 | 50",
        ),
        (
            "SELECT m FROM (SELECT strftime('%Y-%m', to_date(day)) AS \"m\" FROM data) "
            "WHERE m >= '2025-05'",
            "2026-05",
        ),
        (
            "WITH t AS (SELECT strftime('%d.%m.%Y', to_date(day)) AS d, n FROM data) "
            "SELECT n FROM t WHERE d = '05.04.2025'",
            "20",
        ),
        (
            "SELECT SUM(CASE strftime('%Y-%m', to_date(day)) WHEN '2025-04' THEN n END) FROM data",
            "50",
        ),
    ],
)
def test_a_month_can_have_a_name(ask: Ask, sql: str, rows: str) -> None:
    """BB-957: a question by month was sent back with the advice to write a day."""
    assert ask(_YEARS, sql) == rows


_PAID_OR_NOT = "owner,paid\nAna,Yes\nAna,No\nBen,Yes\n"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (
            "WITH t AS (SELECT owner, CASE WHEN paid = 'Yes' THEN 1 ELSE 0 END AS paid FROM data) "
            "SELECT owner, SUM(paid) FROM t GROUP BY owner",
            "Ana | 1 / Ben | 1",
        ),
        ("SELECT AVG(paid) FROM (SELECT IIF(paid = 'Yes', 1.0, 0) AS paid FROM data)", "0.666"),
        ("SELECT COUNT(*) FROM (SELECT paid = 'Yes' AS Paid FROM data) WHERE paid = 1", "2"),
        ("SELECT SUM(paid) FROM (SELECT COUNT(*) AS paid FROM data GROUP BY owner)", "3"),
        ("SELECT SUM(p) FROM (SELECT paid LIKE 'y%' AS p FROM data)", "2"),
    ],
)
def test_a_new_name_can_be_a_truth_value(ask: Ask, sql: str, rows: str) -> None:
    """BB-967: SUM(paid) was refused, although an inner SELECT had made it 0 or 1."""
    assert ask(_PAID_OR_NOT, sql).startswith(rows)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT paid = 'Yes' AS paid FROM data WHERE paid",
        "SELECT SUM(paid) FROM (SELECT paid FROM data)",
        "SELECT SUM(paid) FROM (SELECT COALESCE(paid, 'No') AS paid FROM data)",
        "SELECT owner, (SELECT SUM(paid) FROM data) AS total FROM data",
        "SELECT owner, SUM(paid) AS paid FROM data WHERE owner >= (SELECT MIN(owner) FROM data) "
        "GROUP BY owner",
        "WITH t AS (SELECT * FROM data) SELECT SUM(paid) AS paid FROM t",
        "SELECT SUM(paid) FROM (SELECT UPPER(paid) AS paid FROM data)",
        "WITH t AS (SELECT paid = 'Yes' AS paid FROM data) SELECT SUM(d.paid) FROM data AS d, t",
        "SELECT SUM(p) FROM (SELECT paid AS p FROM data)",
        "SELECT COUNT(*) FROM (SELECT paid AS p FROM data) WHERE NOT p",
    ],
)
def test_a_text_that_is_passed_on_is_no_truth_value(ask: Ask, sql: str) -> None:
    assert "SQLite takes no text for true" in ask(_PAID_OR_NOT, sql)


def test_the_advice_names_the_texts_that_are_there(ask: Ask) -> None:
    """The inner SELECT writes Y and N, so a comparison with Yes finds nothing."""
    inner = "SELECT CASE paid WHEN 'Yes' THEN 'Y' ELSE 'N' END AS Done FROM data"

    assert "use SUM(Done = 'Y')" in ask(_PAID_OR_NOT, f"SELECT SUM(Done) FROM ({inner})")
    assert ask(_PAID_OR_NOT, f"SELECT SUM(Done = 'Y') FROM ({inner})") == "2"


def test_the_advice_asks_for_yes_if_there_are_only_other_texts(ask: Ask) -> None:
    only_no = "SELECT SUM(paid) FROM (SELECT paid FROM data WHERE paid = 'No')"

    assert "use SUM(paid = 'Yes')" in ask(_PAID_OR_NOT, only_no)
    new_ones = "SELECT SUM(p) FROM (SELECT IIF(paid = 'Yes', 'paid', 'open') AS p FROM data)"
    assert "use SUM(p = 'paid')" in ask(_PAID_OR_NOT, new_ones)


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT COUNT(*) FILTER (WHERE paid) FROM data", "0"),
        ("SELECT SUM(paid) FROM data", "0"),
        ("SELECT id FROM data WHERE NOT paid ORDER BY id", "3 / 4"),
        ("SELECT SUM(p * qty) FROM (SELECT paid AS p, qty FROM data)", "0"),
    ],
)
def test_a_column_with_only_no_is_false(ask: Ask, sql: str, rows: str) -> None:
    """BB-1058: the advice was to count the rows with 'No' in a question for the paid ones."""
    table = "id,paid,qty\n3,No,3\n4,No,4\n"

    assert ask(table, sql) == rows
    assert "SQLite takes no text for true" in ask(table, "SELECT id FROM data WHERE paid = 0")
