"""BB-925: TBD and n/a among dates counted as dates in the far future."""

from __future__ import annotations

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_BILLS = """id,due,price
1,2026-02-28,10
2,n/a,20
3,2026-04-03,40
4,TBD,80
5,2027-01-15,160
6,-,320
7,2026-03-20,640
"""


def _ask(sql: str, text: str = _BILLS) -> list[str]:
    rows = ask(Source(text, "csv", ("data",)), sql).split("\n\n", 1)[1].splitlines()[1:]
    return rows[: next(n for n, row in enumerate(rows) if row.startswith(("(", "No rows")))]


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT COUNT(*) FROM data WHERE {} > '2026-03-01'", ["3"]),
        ("SELECT SUM(price) FROM data WHERE {} < '2026-03-01'", ["10"]),
        ("SELECT id FROM data WHERE '2026-04-01' <= {} ORDER BY id", ["3", "5"]),
        ("SELECT MAX({}) FROM data", ["2027-01-15"]),
        ("SELECT MIN({}) FROM data", ["2026-02-28"]),
        (
            "SELECT COUNT(DISTINCT id) FROM data WHERE {} NOT BETWEEN '2026-01' AND '2026-12'",
            ["1"],
        ),
        ("SELECT COUNT(*) FROM data WHERE substr({}, 1, 7) >= '2026-04'", ["2"]),
        ("SELECT COUNT(*) FROM data WHERE {} > '2026-03-01' AND due <> 'TBD'", ["3"]),
        ("WITH t AS (SELECT id, {} AS day FROM data) SELECT id FROM t WHERE day > '2027'", ["5"]),
        ("SELECT id FROM data ORDER BY {} DESC LIMIT 1", ["5"]),
    ],
)
def test_a_word_is_neither_before_nor_after_a_date(sql: str, rows: list[str]) -> None:
    """The last bill was due on n/a, and 5 of 7 were due after 1 March."""
    with pytest.raises(QueryError, match=r"is no date, but .* Use to_date\(due\), which has no"):
        _ask(sql.format("due"))
    assert _ask(sql.format("to_date(due)")) == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT COUNT(*) FROM data", ["7"]),
        ("SELECT COUNT(CAST(due AS TEXT)), MAX(to_date(due)) FROM data", ["7 | 2027-01-15"]),
        ("SELECT id FROM data WHERE due = 'TBD' OR to_date(due) > '2027-01-01'", ["4", "5"]),
        (
            "SELECT id FROM data WHERE due > '2027' AND due NOT IN ('TBD', 'n/a', '-')",
            ["5"],
        ),
        ("SELECT due, COUNT(*) FROM data WHERE price > 100 GROUP BY due ORDER BY due DESC", 3),
        ("SELECT id, due FROM data WHERE strftime('%Y', due) = '2027'", ["5 | 2027-01-15"]),
        ("SELECT id FROM data WHERE due <= '2027-01-15' AND due >= '2027-01-01'", ["5"]),
        ("SELECT CASE WHEN due < '2025-01-01' THEN 'late' END FROM data WHERE id < 6", 5),
    ],
)
def test_a_question_that_the_words_dont_change_is_answered(sql: str, rows: list[str] | int) -> None:
    answer = _ask(sql)

    assert (len(answer) if isinstance(rows, int) else answer) == rows


def test_the_refusal_says_where_the_word_comes() -> None:
    first = "id,due\n1,2026-02-28\n2,-\n3,2026-04-03\n"

    with pytest.raises(QueryError, match="'-' in due is no date, but SQLite puts it before each"):
        _ask("SELECT id FROM data ORDER BY due LIMIT 1", first)
    with pytest.raises(QueryError, match="'n/a' in due is no date, but SQLite puts it after each"):
        _ask("SELECT MAX(due) FROM data")


_LOANS = """tool,lent,due
Drill,2026-01-05,2026-01-20
Saw,2026-01-10,2026-03-15
Ladder,2026-02-01,TBD
"""


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT tool FROM data WHERE {} > date(lent, '+30 days')", ["Saw"]),
        ("SELECT tool FROM data WHERE {} > date(lent, '+30 days') ORDER BY tool LIMIT 5", ["Saw"]),
        (
            "SELECT tool, strftime('%d.%m.%Y', lent) FROM data WHERE {} > '2026-02-01'",
            ["Saw | 10.01.2026"],
        ),
    ],
)
def test_a_date_function_elsewhere_changes_nothing(sql: str, rows: list[str]) -> None:
    """BB-943: the question was cut in the middle, so SQLite missed a column "date"."""
    with pytest.raises(QueryError, match=r"'TBD' in due is no date, but SQLite puts it after"):
        _ask(sql.format("due"), _LOANS)

    assert _ask(sql.format("to_date(due)"), _LOANS) == rows
