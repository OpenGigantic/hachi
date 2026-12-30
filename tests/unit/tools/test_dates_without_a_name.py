"""BB-921: a question can sort by dates without naming their column."""

from __future__ import annotations

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_BILLS = "id,due\n1,28.02.2026\n2,03.04.2026\n3,15.01.2027\n4,20.03.2026\n"
_RENAMED = "WITH t(a, b) AS (SELECT * FROM data) SELECT"
_PAID = "(SELECT '2026-02-28' AS {}, 1 AS paid)"


def _ask(sql: str, text: str = _BILLS) -> list[str]:
    rows = ask(Source(text, "csv", ("data",)), sql).split("\n\n", 1)[1].splitlines()[1:]
    return rows[: next(n for n, row in enumerate(rows) if row.startswith(("(", "No rows")))]


@pytest.mark.parametrize(
    ("sql", "better", "rows"),
    [
        (
            "SELECT * FROM data ORDER BY 2 DESC LIMIT 1",
            "SELECT * FROM data ORDER BY to_date(due) DESC LIMIT 1",
            ["3 | 15.01.2027"],
        ),
        (
            "SELECT * FROM data WHERE to_date(due) < '2027-01-01' ORDER BY 2",
            "SELECT * FROM data WHERE to_date(due) < '2027-01-01' ORDER BY to_date(due)",
            ["1 | 28.02.2026", "4 | 20.03.2026", "2 | 03.04.2026"],
        ),
        (
            f"{_RENAMED} a FROM t ORDER BY b DESC LIMIT 1",
            f"{_RENAMED} a FROM t ORDER BY to_date(b) DESC LIMIT 1",
            ["3"],
        ),
        (f"{_RENAMED} MAX(b) FROM t", f"{_RENAMED} MAX(to_date(b)) FROM t", ["2027-01-15"]),
        (
            f"SELECT SUM(paid) FROM data NATURAL JOIN {_PAID.format('due')}",
            f"SELECT SUM(paid) FROM data JOIN {_PAID.format('day')} ON to_date(due) = day",
            ["1"],
        ),
    ],
)
def test_a_wrong_order_of_a_column_without_a_name_is_refused(
    sql: str, better: str, rows: list[str]
) -> None:
    """The check found the wrong order, but had no advice, and so it said nothing."""
    with pytest.raises(QueryError, match=r"Use to_date\(due\), which is '2026-02-28'"):
        _ask(sql)
    assert _ask(better) == rows


def test_the_advice_for_a_name_with_quotes_works() -> None:
    text = _BILLS.replace("due", '"due ""soon"""')
    last = "SELECT id FROM data ORDER BY {} DESC LIMIT 1"

    with pytest.raises(QueryError, match=r'Use to_date\("due ""soon"""\)'):
        _ask(last.format('"due ""soon"""'), text)
    assert _ask(last.format('to_date("due ""soon""")'), text) == ["3"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM data",
        "SELECT * FROM data ORDER BY 1",
        "SELECT DISTINCT * FROM data",
        "SELECT * FROM data NATURAL JOIN data",
        "SELECT * FROM data WHERE to_date(due) > '2026-01-01' ORDER BY to_date(due)",
    ],
)
def test_a_right_answer_with_all_columns_is_given(sql: str) -> None:
    assert len(_ask(sql)) == 4
