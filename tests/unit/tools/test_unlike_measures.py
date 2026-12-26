"""BB-1116: of 2 kg, 3 l, and 10 kg, the largest amount was 3 l, without a word."""

from __future__ import annotations

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_AMOUNTS = "id,amount\n1,2 kg\n2,3 l\n3,10 kg\n"
_ONE_DIGIT = "id,amount\n1,2 kg\n2,3 l\n3,9 kg\n4,1 l\n"


def _ask(sql: str, table: str = _AMOUNTS) -> list[str]:
    """Return the rows of an answer, and what is behind them."""
    return ask(Source(table, "csv"), sql).split("\n\n", 1)[1].splitlines()[1:]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT MAX(amount) FROM data",
        "SELECT MIN(amount) FROM data",
        "SELECT id FROM data ORDER BY amount DESC LIMIT 1",
        "SELECT COUNT(*) FROM data WHERE amount > '5 kg'",
    ],
)
def test_kilograms_and_liters_are_compared_with_a_remark(sql: str) -> None:
    *_, remark = _ask(sql)

    assert "amount has amounts in kg and l, which can't be compared" in remark
    assert "GROUP BY unit_of(amount) or WHERE unit_of(amount) = 'kg'." in remark


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT MAX({}) FROM data WHERE unit_of(amount) = 'kg'", ["10"]),
        ("SELECT unit_of(amount), MAX({}) FROM data GROUP BY 1", ["kg | 10", "l | 3"]),
        ("SELECT id FROM data WHERE amount LIKE '%kg' ORDER BY {} DESC LIMIT 1", ["3"]),
        ("SELECT id FROM data WHERE unit_of(amount) = 'kg' ORDER BY {}", ["1", "3"]),
        ("SELECT id FROM data WHERE unit_of(amount) = 'kg' AND {} > {five}", ["3"]),
        ("SELECT id FROM data WHERE {} > {five} AND unit_of(amount) = 'kg'", ["3"]),
    ],
)
def test_the_letters_of_amounts_in_one_unit_are_not_compared(sql: str, rows: list[str]) -> None:
    with pytest.raises(QueryError, match=r"Use to_number\(amount\) instead of amount there"):
        _ask(sql.format("amount", five="'5 kg'"))

    assert _ask(sql.format("to_number(amount)", five=5))[:-1] == rows


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (_AMOUNTS, "SELECT id FROM data WHERE amount = '10 kg'", ["3"]),
        (_AMOUNTS, "SELECT amount FROM data ORDER BY id", ["2 kg", "3 l", "10 kg"]),
        (_AMOUNTS, "SELECT COUNT(DISTINCT amount) FROM data", ["3"]),
        (
            _ONE_DIGIT,
            "SELECT unit_of(amount), MAX(amount) FROM data GROUP BY 1",
            ["kg | 9 kg", "l | 3 l"],
        ),
        (
            _ONE_DIGIT,
            "SELECT id FROM data WHERE amount > '5 kg' AND unit_of(amount) = 'kg'",
            ["3"],
        ),
    ],
)
def test_other_questions_about_such_a_column_get_no_remark(
    table: str, sql: str, rows: list[str]
) -> None:
    count = f"({len(rows)} row{'s' if len(rows) > 1 else ''})"

    assert _ask(sql, table) == [*rows, count]


def test_the_remark_names_the_column_with_two_units() -> None:
    """BB-1116: the first column that was sorted was named, also if the other one was wrong."""
    table = "size,amount\n1 m,2 kg\n2 m,3 l\n5 min,10 kg\n"
    sql = "SELECT MIN(size), MAX(amount) FROM data WHERE size LIKE '% m'"
    *_, remark = _ask(sql, table)

    assert remark.count("which can't be compared") == 1
    assert "amount has amounts in kg and l" in remark
