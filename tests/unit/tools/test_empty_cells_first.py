"""BB-926: the cheapest product was the one without a price."""

from __future__ import annotations

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_PRODUCTS = """name,price,since,kind
Lamp,25,2026-03-01,x
Table,,2026-02-01,y
Chair,40,,x
Bed,300,2026-05-01,y
"""
_GERMAN = """name,price,since,kind
Lamp,"25,50 €",01.03.2026,x
Table,,01.02.2026,y
Chair,"40,00 €",,x
Bed,"1.300,00 €",01.05.2026,y
"""
_NUMBERED = "SELECT name, {}() OVER (PARTITION BY kind ORDER BY price{}) AS place FROM data"


def _ask(sql: str, text: str = _PRODUCTS) -> list[str]:
    rows = ask(Source(text, "csv", ("data",)), sql).split("\n\n", 1)[1].splitlines()[1:]
    return rows[: next(n for n, row in enumerate(rows) if row.startswith(("(", "No rows")))]


@pytest.mark.parametrize(
    ("text", "sql", "term", "rows"),
    [
        (_PRODUCTS, "SELECT name FROM data ORDER BY {} LIMIT 1", "price", ["Lamp"]),
        (
            _PRODUCTS,
            "SELECT name FROM data ORDER BY {}, name LIMIT 2",
            "price ASC",
            ["Lamp", "Chair"],
        ),
        (_PRODUCTS, "SELECT name FROM data ORDER BY {} LIMIT 1", "since", ["Table"]),
        (_PRODUCTS, "SELECT name, price FROM data ORDER BY {} LIMIT 1", "2", ["Lamp | 25"]),
        (_PRODUCTS, "SELECT name FROM data ORDER BY kind DESC, {} LIMIT 1", "price", ["Bed"]),
        (_GERMAN, "SELECT name FROM data ORDER BY {} LIMIT 1", "price", ["Lamp"]),
        (_GERMAN, "SELECT name FROM data ORDER BY {} LIMIT 1", "to_number(price)", ["Lamp"]),
        (_GERMAN, "SELECT name FROM data ORDER BY {} LIMIT 1", "to_date(since)", ["Table"]),
        (
            _PRODUCTS,
            "SELECT * FROM (SELECT name FROM data ORDER BY {} LIMIT 1) ORDER BY 1",
            "abs(price - 30)",
            ["Lamp"],
        ),
    ],
)
def test_an_empty_cell_is_not_the_first_one(
    text: str, sql: str, term: str, rows: list[str]
) -> None:
    with pytest.raises(QueryError) as refusal:
        _ask(sql.format(term), text)

    assert f"rows without a value in {term} first" in str(refusal.value)
    assert f"Write {term} NULLS LAST, or {term} NULLS FIRST" in str(refusal.value)
    assert _ask(sql.format(f"{term} NULLS LAST"), text) == rows
    assert _ask(sql.format(f"{term} NULLS FIRST"), text)


@pytest.mark.parametrize("function", ["ROW_NUMBER", "RANK", "DENSE_RANK"])
def test_an_empty_cell_has_not_the_first_place(function: str) -> None:
    cheapest = f"SELECT name FROM ({_NUMBERED.format(function, '{}')}) WHERE place = 1 ORDER BY 1"

    with pytest.raises(QueryError, match="Write price NULLS LAST"):
        _ask(cheapest.format(""))
    assert _ask(cheapest.format(" NULLS LAST")) == ["Bed", "Lamp"]


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT name FROM data ORDER BY price", ["Table", "Lamp", "Chair", "Bed"]),
        ("SELECT name FROM data ORDER BY price DESC LIMIT 1", ["Bed"]),
        ("SELECT name FROM data ORDER BY name LIMIT 2", ["Bed", "Chair"]),
        ("SELECT name FROM data WHERE price > 0 ORDER BY price LIMIT 1", ["Lamp"]),
        ("SELECT name FROM data WHERE since IS NULL ORDER BY since LIMIT 1", ["Chair"]),
        ("SELECT kind FROM data GROUP BY kind ORDER BY SUM(price) LIMIT 1", ["x"]),
        ("SELECT name FROM data ORDER BY price LIMIT 10", ["Table", "Lamp", "Chair", "Bed"]),
    ],
)
def test_an_order_without_an_empty_first_row_is_answered(sql: str, rows: list[str]) -> None:
    assert _ask(sql) == rows
