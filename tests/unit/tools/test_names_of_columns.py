"""BB-903: columns whose names have brackets or quotes in them, or are words of SQL."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_CELLS = (("A", "1,200.50"), ("A", "950.00"), ("B", "80.00"), ("B", "2,000.00"))
_IN_BRACKETS = ["Betrag [€]", "[x]", "a]b", "total [net] (EUR)"]
_IN_QUOTES = ['pr"ice', '"q"', "`t`", "it's"]
_WORDS_OF_SQL = ["by", "end", "limit", "order", "select", "desc"]


def _write(name: str) -> tuple[str, str]:
    """Return a table with amounts, and the name of its column as SQL has it."""
    quoted = '"' + name.replace('"', '""') + '"'
    rows = (f'{group},"{amount}"\n' for group, amount in _CELLS)
    return "".join([f"grp,{quoted}\n", *rows]), quoted


@pytest.mark.parametrize("name", [*_IN_BRACKETS, *_IN_QUOTES, *_WORDS_OF_SQL])
def test_amounts_are_not_misread_under_any_name(ask: Ask, name: str) -> None:
    """With ``Betrag [€]``, SUM gave 1033 without a word, because 1,200.50 is 1 for SQLite."""
    table, column = _write(name)

    refused = ask(table, f"SELECT SUM({column}) FROM data")

    assert refused.startswith("Error: SQLite doesn't read the amount '1,200.50' as a number")
    assert ask(table, f"SELECT SUM(to_number({column})) FROM data") == "4230.5"
    highest = f"SELECT grp FROM data GROUP BY grp HAVING MAX({column}) > 1500"
    assert ask(table, highest).startswith("Error: ")
    assert ask(table, highest.replace(column, f"to_number({column})")) == "B"


@pytest.mark.parametrize("name", [*_IN_BRACKETS, *_IN_QUOTES, *_WORDS_OF_SQL])
def test_an_order_by_amounts_works_under_any_name(ask: Ask, name: str) -> None:
    """The BY of ``ORDER BY`` was taken for a column called ``by``, and the question refused."""
    table, column = _write(name)

    assert ask(table, f"SELECT {column} FROM data ORDER BY {column} DESC LIMIT 1") == "2,000.00"
    totals = f"SELECT grp, SUM(to_number({column})) AS s FROM data GROUP BY grp ORDER BY s DESC"
    assert ask(table, totals) == "A | 2150.5 / B | 2080"


@pytest.mark.parametrize(
    "name",
    ["by", "end", "offset", "like", "glob", "asc", "desc", "nulls", "over", "partition", "with"],
)
def test_a_word_of_sql_can_be_a_column_without_quotes(ask: Ask, name: str) -> None:
    """SQLite takes ``SUM(end)`` and ``ORDER BY by``, so the amounts there are looked at too."""
    table, _ = _write(name)

    assert f"Use to_number({name})" in ask(table, f"SELECT SUM({name}) FROM data")
    assert ask(table, f"SELECT SUM(to_number({name})) FROM data") == "4230.5"
    assert ask(table, f"SELECT {name} FROM data ORDER BY {name} DESC LIMIT 1") == "2,000.00"
    kinds = f"CASE WHEN to_number({name}) > 900 THEN 1 ELSE 0 END"
    assert ask(table, f"SELECT SUM({kinds}) FROM data") == "3"
