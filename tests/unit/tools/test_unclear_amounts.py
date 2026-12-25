"""BB-906: amounts such as 3.500, which are 3500 in one country and 3.5 in another."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SALARIES = "name;pay\nAnna;3.500\nBen;4.200\nCem;2.900\n"
_IN_EUROS = "name\tpay\nAnna\t3.500 €\nBen\t4.200 €\nCem\t2.900 €\n"
_WITH_RENT = 'name,pay,rent\nAnna,3.500,"1.200,50"\nBen,4.200,"900,00"\n'
_BOTH = "Use to_number(pay, ',') if '3.500{unit}' is 3500, or to_number(pay, '.') if it is 3.5."


@pytest.mark.parametrize(("table", "unit"), [(_SALARIES, ""), (_IN_EUROS, " €")])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(to_number(pay)) FROM data",
        "SELECT name FROM data WHERE to_number(pay) > 3000",
        "SELECT SUM(pay) FROM data",
        "SELECT name FROM data WHERE pay = 3500",
        "SELECT name FROM data WHERE 3500 = pay",
        "SELECT name FROM data WHERE pay IN (3500, 4200)",
        "SELECT name FROM data WHERE pay <> 3500",
    ],
)
def test_no_reading_is_chosen_without_a_word(ask: Ask, table: str, unit: str, sql: str) -> None:
    """The salaries made 10.6 together, and nobody had more than 3000."""
    refused = ask(table, sql)

    assert refused.startswith("Error: ")
    assert _BOTH.format(unit=unit) in refused.replace("to_number(...", "to_number(pay")


@pytest.mark.parametrize(
    ("sql", "right"),
    [
        ("SELECT SUM(to_number(pay, ',')) FROM data", "10600"),
        ("SELECT SUM(to_number(pay, '.')) FROM data", "10.6"),
        ("SELECT name FROM data WHERE to_number(pay, ',') = 3500", "Anna"),
        ("SELECT pay FROM data WHERE name = 'Ben'", "4.200"),
        ("SELECT COUNT(DISTINCT pay) FROM data", "3"),
    ],
)
def test_a_question_that_says_what_they_are_is_answered(ask: Ask, sql: str, right: str) -> None:
    assert ask(_SALARIES, sql) == right


def test_another_column_with_a_decimal_comma_tells_what_they_are(ask: Ask) -> None:
    """In a file with commas between the cells, 3.500 was 3.5 beside a rent of 1.200,50."""
    assert ask(_WITH_RENT, "SELECT SUM(to_number(pay)) FROM data") == "7700"
    assert ask(_WITH_RENT, "SELECT name FROM data WHERE pay > 4000") == "Ben"


def test_decimals_of_an_english_file_stay_decimals(ask: Ask) -> None:
    table = "name,volume,price\nA,3.500,12.50\nB,1.250,9.99\n"

    assert ask(table, "SELECT SUM(volume) FROM data") == "4.75"


def test_a_column_that_does_not_tell_makes_no_other_one_unclear(ask: Ask) -> None:
    """``1.200 €`` is in both files, and only the first one has decimals too."""
    clear, unclear = 'id,rent\n1,1.200 €\n2,"2.500,50 €"\n', "id,pay\n1,1.200 €\n2,4.200 €\n"
    asked = 'SELECT {} FROM data JOIN "b.csv" b ON b.id = data.id'

    assert ask(clear, asked.format("SUM(to_number(rent))"), b=unclear) == "3700.5"
    assert ask(clear, asked.format("MAX(rent)"), b=unclear) == "2.500,50 €"
    assert ask(unclear, asked.format("SUM(to_number(rent))"), b=clear) == "3700.5"
    assert ask(clear, asked.format("SUM(to_number(pay))"), b=unclear) == "5400"


def test_the_decimal_point_of_another_column_does_not_settle_it(ask: Ask) -> None:
    table = 'id,price,rent\n1,"1,200.50",1.200 €\n2,"2,500.00",4.200 €\n'

    assert "Use to_number(..., ',') if '1.200 €' is 1200" in ask(
        table, "SELECT SUM(to_number(rent)) FROM data"
    )
    assert ask(table, "SELECT SUM(to_number(price)) FROM data") == "3700.5"
