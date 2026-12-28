"""BB-930: a question for the rows without a price left out those with TBC."""

from __future__ import annotations

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_TRIPS = """trip,cost,back
Leeds,£38.40,03/02/2026
York,TBC,?
Hull,,
Bath,£1,120.00,14/02/2026
Rye,£9.00,28/02/2026
""".replace("£1,120.00", '"£1,120.00"')
_DONATIONS = """giver,amount
Ana,$500.00
Leo,MXN 300
Eva,120
Ivo,por definir
Mia,
Sol,"$1,200.00"
"""
_SIZES = "shirt,size\na,38\nb,M\nc,\nd,40\ne,42\nf,44\ng,46\n"
_MORE_SIZES = "shirt,size\na,38\nb,M\nc,\nd,L\ne,S\nf,40\ng,M\n"


def _ask(sql: str, text: str = _TRIPS) -> list[str]:
    rows = ask(Source(text, "csv", ("data",)), sql).split("\n\n", 1)[1].splitlines()[1:]
    return rows[: next(n for n, row in enumerate(rows) if row.startswith(("(", "No rows")))]


@pytest.mark.parametrize(
    ("sql", "column", "better", "rows"),
    [
        (
            "SELECT COUNT(*) AS n FROM data WHERE cost IS NULL OR TRIM(cost) = ''",
            "cost",
            "SELECT COUNT(*) AS n FROM data WHERE to_number(cost) IS NULL",
            ["2"],
        ),
        (
            "SELECT COUNT(*) AS total_trips, SUM(CASE WHEN cost IS NULL OR TRIM(cost) = '' THEN 1 "
            "ELSE 0 END) AS no_cost FROM data",
            "cost",
            "SELECT COUNT(*), SUM(CASE WHEN to_number(cost) IS NULL THEN 1 ELSE 0 END) FROM data",
            ["5 | 2"],
        ),
        (
            "SELECT COUNT(*) AS total_rows, COUNT(cost) AS with_amount FROM data",
            "cost",
            "SELECT COUNT(*) AS total_rows, COUNT(to_number(cost)) AS with_amount FROM data",
            ["5 | 3"],
        ),
        (
            "SELECT COUNT(NULLIF(TRIM(d.cost), '')) AS with_amount FROM data d",
            "cost",
            "SELECT COUNT(to_number(d.cost)) AS with_amount FROM data d",
            ["3"],
        ),
        (
            'SELECT trip FROM data WHERE "cost" ISNULL',
            "cost",
            'SELECT trip FROM data WHERE to_number("cost") ISNULL',
            ["York", "Hull"],
        ),
        (
            "SELECT trip FROM data WHERE cost IS NOT NULL AND cost <> ''",
            "cost",
            "SELECT trip FROM data WHERE to_number(cost) IS NOT NULL",
            ["Leeds", "Bath", "Rye"],
        ),
        (
            "SELECT COUNT(*) AS undelivered FROM data WHERE back IS NULL OR TRIM(back) = ''",
            "back",
            "SELECT COUNT(*) AS undelivered FROM data WHERE to_date(back) IS NULL",
            ["2"],
        ),
        (
            "SELECT COUNT(*) FROM (SELECT cost AS c FROM data) WHERE COALESCE(c, '') = ''",
            "cost",
            "SELECT COUNT(*) FROM (SELECT cost AS c FROM data) WHERE to_number(c) IS NULL",
            ["2"],
        ),
    ],
)
def test_a_word_for_no_value_is_not_overlooked(
    sql: str, column: str, better: str, rows: list[str]
) -> None:
    with pytest.raises(QueryError) as refusal:
        _ask(sql)

    word, read = ("'TBC'", "to_number") if column == "cost" else ("'?'", "to_date")
    assert f"{word} in {column} is no" in str(refusal.value)
    assert f"{read}({column})" in str(refusal.value)
    assert _ask(better) == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT COUNT(CAST(size AS TEXT)) FROM data", ["6"]),
        ("SELECT COUNT(*) FROM data WHERE CAST(size AS TEXT) IS NULL", ["1"]),
    ],
)
def test_a_word_that_is_a_value_counts_with_a_cast(sql: str, rows: list[str]) -> None:
    """The refusal names this way for one word among whole numbers, where nothing tells."""
    with pytest.raises(QueryError, match=r"CAST\(size AS TEXT\) if such a word is a value"):
        _ask("SELECT COUNT(size) FROM data", _SIZES)

    assert _ask(sql, _SIZES) == rows


@pytest.mark.parametrize(
    ("sql", "row"),
    [
        ("SELECT COUNT(DISTINCT size) FROM data", "5"),
        ("SELECT COUNT(size) FROM data", "6"),
        ("SELECT COUNT(*) FROM data WHERE size IS NULL", "1"),
    ],
)
def test_the_words_among_sizes_are_values(sql: str, row: str) -> None:
    assert _ask(sql, _MORE_SIZES) == [row]


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        # The answer shows the word.
        ("SELECT trip, cost FROM data WHERE cost IS NOT NULL AND trip < 'M'", ["Leeds | £38.40"]),
        (
            "SELECT cost, COUNT(cost) FROM data WHERE cost LIKE '%B%' GROUP BY cost",
            ["TBC | 1"],
        ),
        # The question names it.
        ("SELECT COUNT(*) FROM data WHERE cost IS NULL OR cost IN ('', 'TBC')", ["2"]),
        ("SELECT COUNT(*) FROM data WHERE cost IS NOT NULL AND cost <> 'TBC'", ["3"]),
        # It makes no difference.
        ("SELECT AVG(to_number(cost)) FROM data WHERE cost IS NOT NULL AND trip = 'Rye'", ["9"]),
        ("SELECT COUNT(*), COUNT(trip) FROM data", ["5 | 5"]),
        ("SELECT COUNT(*) FROM data WHERE trip IS NULL OR TRIM(trip) = ''", ["0"]),
    ],
)
def test_a_question_that_sees_to_the_word_is_answered(sql: str, rows: list[str]) -> None:
    assert [row for row in _ask(sql) if not row.startswith("Bath")] == rows


@pytest.mark.parametrize(
    ("sql", "row"),
    [
        ("SELECT COUNT(*) FROM data WHERE to_number(amount) IS NULL", "2"),
        ("SELECT COUNT(*), COUNT(to_number(amount)) FROM data", "6 | 4"),
    ],
)
def test_the_way_out_works_with_two_currencies(sql: str, row: str) -> None:
    """Only a sum or an order needs one currency."""
    assert _ask(sql, _DONATIONS) == [row]


def test_a_sum_beside_a_count_still_needs_one_currency() -> None:
    with pytest.raises(QueryError, match=r"\$ and MXN"):
        _ask("SELECT COUNT(to_number(amount)), SUM(to_number(amount)) FROM data", _DONATIONS)
