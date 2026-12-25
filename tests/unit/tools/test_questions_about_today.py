"""BB-920: a question that asks for today is checked like any other."""

from __future__ import annotations

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_BILLS = """id,sent,kind,price
1,02.03.2020,rent,"1,234.50"
2,28.02.2020,food,99.90
3,15.01.2020,rent,980.00
4,16.01.2020,food,107.40
"""
_TODAY = (
    *("date('now')", "DATE( 'NOW', '-30 days')", "date()", "CURRENT_DATE", "current_timestamp"),
    *("datetime('now', 'localtime')", "strftime('%Y-%m-%d', 'now')", "strftime('%Y') || '-01-01'"),
)


def _ask(sql: str, text: str = _BILLS) -> list[str]:
    rows = ask(Source(text, "csv", ("data",)), sql).split("\n\n", 1)[1].splitlines()[1:]
    return rows[: next(n for n, row in enumerate(rows) if row.startswith(("(", "No rows")))]


@pytest.mark.parametrize("today", _TODAY)
def test_a_sum_of_rounded_amounts_until_today_is_right(today: str) -> None:
    """``CEIL`` read 1,234.50 as 1, so the sum was 1189 instead of 2423."""
    total = f"SELECT SUM(CEIL({{}})) FROM data WHERE to_date(sent) < {today}"

    with pytest.raises(QueryError, match=r"Use to_number\(price\)"):
        _ask(total.format("price"))
    assert _ask(total.format("to_number(price)")) == ["2423"]


@pytest.mark.parametrize("today", _TODAY)
def test_the_kind_with_the_largest_bill_until_today_is_right(today: str) -> None:
    """The largest bill of each kind was right, but then they were sorted by their letters."""
    largest = f"""
        WITH largest(kind, bill) AS (
            SELECT kind, MAX({{0}}) FROM data WHERE to_date(sent) < {today} GROUP BY kind
        )
        SELECT kind FROM largest ORDER BY bill DESC LIMIT 1
    """

    with pytest.raises(QueryError, match=r"Use to_number\(price\)"):
        _ask(largest.format("price"))
    assert _ask(largest.format("to_number(price)")) == ["rent"]


@pytest.mark.parametrize("today", _TODAY)
def test_a_date_that_is_compared_with_today_is_read(today: str) -> None:
    with pytest.raises(QueryError, match=r"Use to_date\(sent\)"):
        _ask(f"SELECT id FROM data WHERE sent < {today} AND sent > '01.02.2020'")
    assert _ask(f"SELECT COUNT(*) FROM data WHERE to_date(sent) < {today}") == ["4"]


@pytest.mark.parametrize(
    "days",
    [
        "julianday('now') - julianday(to_date(sent))",
        "julianday() - julianday(to_date(sent))",
        "(strftime('%f', 'now') + unixepoch('now') - unixepoch(to_date(sent))) / 86400.0",
    ],
)
def test_the_days_until_today_are_answered(days: str) -> None:
    """Both answers were calculated at their own moment, so they were never the same."""
    many = "id,sent\n" + "".join(f"{n},{n % 28 + 1:02}.02.2020\n" for n in range(9_000))

    rows = _ask(f"SELECT sent, {days} > 2000, {days} FROM data ORDER BY id LIMIT 3", many)

    assert [row.rsplit(" | ", 1)[0] for row in rows] == [
        "01.02.2020 | 1",
        "02.02.2020 | 1",
        "03.02.2020 | 1",
    ]


def test_the_word_now_in_a_column_is_a_word() -> None:
    orders = "id,wanted,price\n1,now,5\n2,later,7\n3,now,9\n"

    assert _ask("SELECT id FROM data WHERE wanted IN ('now', 'soon')", orders) == ["1", "3"]
