"""Questions that read the lines of a table, although its columns are there."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_PRICES = 'item,price\na,"1,200.50"\nb,950.00\nc,TBD\nd,300.00\n'
_LOG = "2026-01-01 12:00:00,123 start\n2026-01-01 12:00:01,456 slow, retry\n"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM lines WHERE split_part(text, ',', 2) < '500'",
        "SELECT COUNT(*) FROM lines WHERE CAST(split_part(text, ',', 2) AS REAL) < 500",
        "SELECT SUM(to_number(split_part(l.text, ',', 2))) FROM lines l WHERE number > 1",
    ],
)
def test_the_lines_of_a_table_are_not_taken_apart(ask: Ask, sql: str) -> None:
    """BB-887: the heading and TBD counted as 0, and "1,200.50" was the text '"1'."""
    refused = ask(_PRICES, sql)

    assert refused.startswith("Error")
    assert "the column price of the table data" in refused
    right = ask(_PRICES, "SELECT COUNT(*) FROM data WHERE to_number(price) < 500")
    assert right.startswith("1 / ")


@pytest.mark.parametrize(
    ("table", "sql", "right"),
    [
        (_LOG, "SELECT split_part(text, ',', 1) FROM lines LIMIT 1", "2026-01-01 12:00:00"),
        (_LOG, "SELECT split_part(text, ' ', 2) FROM lines LIMIT 1", "12:00:00,123"),
        (_PRICES, "SELECT split_part(text, ' ', 1) FROM lines LIMIT 1", "item,price"),
        (_PRICES, "SELECT text FROM lines WHERE text LIKE '%TBD'", "c,TBD"),
        (
            "item;price\na;12\nb;30\n",
            "SELECT SUM(split_part(text, ';', 2)) FROM lines WHERE number > 1",
            "42",
        ),
        ("Rao, Asha\nLee, Bo\n", "SELECT split_part(text, ', ', 2) FROM lines", "Asha / Bo"),
        ("Rao,Asha\nLee,Bo\n", "SELECT split_part(text, ',', 2) FROM lines", "Asha / Bo"),
    ],
)
def test_other_lines_can_be_taken_apart(ask: Ask, table: str, sql: str, right: str) -> None:
    assert ask(table, sql) == right


def test_a_column_that_the_lines_lack_is_named_with_its_table(ask: Ask) -> None:
    """BB-887: after "no such column: price", the model took the lines apart."""
    refused = ask(_PRICES, "SELECT COUNT(*) FROM lines WHERE price < 500")

    assert "no such column: price. It is a column of the table data" in refused
