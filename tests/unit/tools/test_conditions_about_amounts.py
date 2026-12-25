"""Conditions about the text of an amount that don't mean what they say."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SIDES = 'text,amount\nSalary,"3,000.00 CR"\nRent,"1,200.50 DR"\n'
_BRACKETS = 'text,amount\nSalary,"3,000.00"\nRent,"(1,200.50)"\n'
_GAPS = 'item,price,stock\na,"1,200",5\nb,-,n/a\nc,n/a,7\nd,950,-\ne,-,1\n'
_GERMAN = "Artikel;Preis\na;950\nb;1.200\nc;12.500\nd;300\ne;1.800\n"
_SHARES = "shop,margin\na,5%\nb,12%\nc,30%\n"


@pytest.mark.parametrize(
    ("table", "mark"), [(_SIDES, "'%DR'"), (_BRACKETS, "'(%'")], ids=["sides", "brackets"]
)
@pytest.mark.parametrize(
    "negated", ["-to_number(amount)", "0 - to_number(amount)", "to_number(amount) * -1"]
)
def test_a_payment_does_not_lose_its_minus_twice(
    ask: Ask, table: str, mark: str, negated: str
) -> None:
    """BB-881: the balance was 4200.5, because to_number had made it negative already."""
    case = "SELECT SUM(CASE WHEN amount LIKE {} THEN {} ELSE to_number(amount) END) FROM data"
    short = f"SELECT SUM(IIF(amount LIKE {mark}, {negated}, to_number(amount))) FROM data"

    factor = f"SUM(to_number(amount) * CASE WHEN amount LIKE {mark} THEN -1 ELSE 1 END)"

    for sql in (case.format(mark, negated), short, f"SELECT {factor} FROM data"):
        refused = ask(table, sql)
        assert refused.startswith("Error")
        assert "to_number(amount) is already -1200.5 for" in refused
        assert "Leave out the minus" in refused
    assert ask(table, "SELECT SUM(to_number(amount)) FROM data") == "1799.5"
    assert ask(table, case.format(mark, "-ABS(to_number(amount))")) == "1799.5"
    side = "SUM(CASE WHEN amount {} THEN {} ELSE 0 END)"
    received = side.format(f"NOT LIKE {mark}", "to_number(amount)")
    sent = side.format(f"LIKE {mark}", "to_number(amount)")
    assert "ABS(to_number(amount))" in ask(table, f"SELECT {received} - {sent} FROM data")
    assert ask(table, f"SELECT {received} + {sent} FROM data") == "1799.5"
    size = sent.replace("to_number(amount)", "ABS(to_number(amount))")
    assert ask(table, f"SELECT {received} - {size} FROM data") == "1799.5"
    assert ask(table, f"SELECT -{sent} FROM data") == "1200.5"
    paid = f"SELECT SUM(CASE WHEN amount LIKE {mark} THEN {negated} ELSE 0 END) FROM data"
    assert ask(table, paid) == "1200.5"


def test_the_advice_shows_that_a_payment_is_below_zero(ask: Ask) -> None:
    sql = "SELECT SUM(CASE WHEN amount LIKE '%DR' THEN -amount ELSE amount END) FROM data"

    refused = ask(_SIDES, sql)

    assert "-1200.5 for '1,200.50 DR'" in refused


@pytest.mark.parametrize(
    ("condition", "right"),
    [
        ("price = '-'", "price IS NULL"),
        ("'-' = price", "price IS NULL"),
        ("price IN ('-', 'n/a')", "price IS NULL"),
        ("price LIKE 'n/a'", "price IS NULL"),
        ("price IS NOT '-'", "price IS NULL"),
        ("stock = 'n/a'", "stock IS NULL"),
        ("LOWER(TRIM(price)) = 'n/a'", "price IS NULL"),
        ("CASE price WHEN '-' THEN 1 ELSE 0 END", "price IS NULL"),
    ],
)
def test_a_cell_without_a_value_is_not_found_by_its_text(
    ask: Ask, condition: str, right: str
) -> None:
    """BB-882: no row had a "-", because such a cell is empty in a column of numbers."""
    refused = ask(_GAPS, f"SELECT item FROM data WHERE {condition}")

    assert refused.startswith("Error")
    assert f"Use {right}" in refused


def test_what_is_right_without_empty_cells_is_answered(ask: Ask) -> None:
    assert ask(_GAPS, "SELECT item FROM data WHERE price IS NULL") == "b / c / e"
    assert ask(_GAPS, "SELECT item FROM data WHERE price <> '-'") == "a / d"
    assert ask(_GAPS, "SELECT item FROM data WHERE price NOT IN ('-', 'n/a')") == "a / d"
    assert ask(_GAPS, "SELECT COUNT(*) FROM data WHERE item = '-'") == "0"
    assert ask(_GAPS, "SELECT COUNT(*) FROM data WHERE price = '-' OR price IS NULL") == "3"


def test_a_blank_cell_in_a_column_of_numbers_is_null(ask: Ask) -> None:
    """The question for blank cells found none, and that sounded like a full column."""
    table = "item,stock\na,5\nb,\nc,7\nd,\n"

    assert "Use stock IS NULL" in ask(table, "SELECT COUNT(*) FROM data WHERE stock = ''")
    assert ask(table, "SELECT COUNT(*) FROM data WHERE stock IS NULL OR stock = ''") == "2"
    assert ask(table, "SELECT COUNT(*) FROM data WHERE stock <> ''") == "2"


def test_a_mark_in_another_column_does_not_make_an_amount_negative(ask: Ask) -> None:
    case = "CASE WHEN text LIKE '%-%' THEN -to_number(amount) ELSE to_number(amount) END"

    assert ask(_BRACKETS, f"SELECT SUM({case}) FROM data") == "1799.5"


@pytest.mark.parametrize(
    ("condition", "right"),
    [
        ("Preis > '1.500'", "c / e"),
        ("Preis BETWEEN '1.000' AND '2.000'", "b / e"),
        ("Preis = '1.200'", "b"),
        ("Preis > 1500", "c / e"),
        ("Preis > 1200.5", "c / e"),
    ],
)
def test_a_limit_in_quotes_is_read_like_the_file(ask: Ask, condition: str, right: str) -> None:
    """BB-883: '1.500' was 1.5, so each price was above it."""
    assert ask(_GERMAN, f"SELECT Artikel FROM data WHERE {condition}") == right


@pytest.mark.parametrize(
    "condition", ["margin > 0.1", "to_number(margin) >= 0.1", "0.1 < margin", "margin > .1"]
)
def test_a_share_is_not_compared_with_a_fraction(ask: Ask, condition: str) -> None:
    refused = ask(_SHARES, f"SELECT shop FROM data WHERE {condition}")

    assert refused.startswith("Error")
    assert "'5%' is 5 here, so write 10 for 10%" in refused
    assert ask(_SHARES, "SELECT shop FROM data WHERE margin > 10") == "b / c"
    assert ask(_SHARES, "SELECT shop FROM data WHERE margin > '10%'") == "b / c"
    assert ask(f"{_SHARES}d,0.5%\n", "SELECT shop FROM data WHERE margin < 0.7") == "d"


_CUT = "CAST(REPLACE(SUBSTR(amount, 1, LENGTH(amount) - {}), ',', '') AS REAL)"


def test_an_amount_does_not_lose_a_digit_with_its_unit(ask: Ask) -> None:
    """BB-889: a model cut " CR" off with four characters, so 695.28 became 695.2."""
    table = 'text,amount\nSalary,"1,200.50 CR"\nGift,695.28 CR\n'

    refused = ask(table, f"SELECT SUM({_CUT.format(4)}) FROM data")

    assert "Use to_number(amount)" in refused
    assert ask(table, f"SELECT SUM({_CUT.format(3)}) FROM data") == "1895.78"


@pytest.mark.parametrize(
    ("table", "sql", "right"),
    [
        ("id,price\n1,$950.00\n2,$12.50\n", "SELECT SUM(SUBSTR(price, 2)) FROM data", "962.5"),
        ('id,seat\n1,"6,6"\n2,"6,7"\n', "SELECT SUM(SUBSTR(seat, 3, 1)) FROM data", "13"),
        ('id,code\n1,"1,200"\n2,950\n', "SELECT MAX(LENGTH(code)) FROM data", "5"),
        ("id,day\n1,5 h\n2,12 h\n", "SELECT COUNT(*) FROM data WHERE SUBSTR(day, 1, 1) = '1'", "1"),
    ],
)
def test_a_part_of_an_amount_can_be_used(ask: Ask, table: str, sql: str, right: str) -> None:
    assert ask(table, sql) == right


@pytest.mark.parametrize(
    ("argument", "right"),
    [
        ("REPLACE(amount, ' CR', '')", "2095.78"),
        ("SUBSTR(amount, 1, LENGTH(amount) - 3)", "2095.78"),
        ("REPLACE(REPLACE(amount, ' CR', ''), ',', '')", "2095.78"),
        ("SUBSTR(amount, 1, LENGTH(amount) - 4)", ""),
    ],
)
def test_to_number_gets_the_whole_number_of_a_cleaned_amount(
    ask: Ask, argument: str, right: str
) -> None:
    """BB-894: only SUM(CAST(...)) was checked for that."""
    table = 'text,amount\nSalary,"1,200.50 CR"\nGift,695.28 CR\nBonus,200.00 CR\n'

    answer = ask(table, f"SELECT SUM(to_number({argument})) FROM data")

    if right:
        assert answer == right
    else:
        assert "Use to_number(amount)" in answer


def test_a_debit_keeps_its_sign_in_to_number(ask: Ask) -> None:
    table = 'text,amount\nSalary,"1,200.50 CR"\nRent,695.28 DR\n'
    cleaned = "to_number(REPLACE(REPLACE(amount, ' CR', ''), ' DR', ''))"

    assert "Use to_number(amount)" in ask(table, f"SELECT SUM({cleaned}) FROM data")


_PEOPLE = "id,name,email,note\n1,Ann,a@x.com,n/a\n2,Ben,,\n3,Cem,c@x.com,ok\n4,Dora,,-\n"


@pytest.mark.parametrize(
    "condition",
    [
        "email = ''",
        "'' = email",
        "TRIM(email) = ''",
        "LENGTH(email) = 0",
        "LENGTH(TRIM(email)) = 0",
        "email IN ('', 'none')",
        "email LIKE ''",
    ],
)
def test_an_empty_text_is_looked_for_as_a_missing_one(ask: Ask, condition: str) -> None:
    """BB-905: an empty cell is NULL, so ``email = ''`` found nobody without an address."""
    sql = f"SELECT name FROM data WHERE {condition}"

    assert "are empty here. Use email IS NULL." in ask(_PEOPLE, sql)
    assert ask(_PEOPLE, "SELECT name FROM data WHERE email IS NULL") == "Ben / Dora"


@pytest.mark.parametrize(
    ("condition", "names"),
    [
        ("email IS NULL OR email = ''", "Ben / Dora"),
        ("COALESCE(email, '') = ''", "Ben / Dora"),
        ("email <> ''", "Ann / Cem"),
        ("LENGTH(email) > 0", "Ann / Cem"),
        ("note = 'n/a'", "Ann"),
        ("note = '-'", "Dora"),
    ],
)
def test_a_right_question_about_empty_texts_is_answered(
    ask: Ask, condition: str, names: str
) -> None:
    assert ask(_PEOPLE, f"SELECT name FROM data WHERE {condition}") == names


def test_a_column_without_empty_cells_can_be_compared_with_an_empty_text(ask: Ask) -> None:
    assert ask(_PEOPLE, "SELECT COUNT(*) FROM data WHERE name = ''") == "0"


_ITEMS = 'name,price\nTea,"1,200.50 €"\nCup,950.00 €\nJar,"2,000.00 €"\nPen,80.00 €\n'


@pytest.mark.parametrize(
    ("condition", "number", "right", "names"),
    [
        ("to_number(price) > '1,000 €'", "1000", "to_number(price) > 1000", "Tea / Jar"),
        ("'1,000 €' < to_number(price)", "1000", "1000 < to_number(price)", "Tea / Jar"),
        ("'1000' < to_number(price)", "1000", "1000 < to_number(price)", "Tea / Jar"),
        ("to_number(price) = '80 €'", "80", "to_number(price) = 80", "Pen"),
        (
            "to_number(price) IN ('80 €', '950 €')",
            "80",
            "to_number(price) IN (80, 950)",
            "Cup / Pen",
        ),
        (
            "ROUND(to_number(price)) > '900 €'",
            "900",
            "ROUND(to_number(price)) > 900",
            "Tea / Cup / Jar",
        ),
    ],
)
def test_a_number_is_not_compared_with_an_amount_in_quotes(
    ask: Ask, condition: str, number: str, right: str, names: str
) -> None:
    """BB-907: ``'1,000 €' < to_number(price)`` found nothing, as each text is above each number."""
    refused = ask(_ITEMS, f"SELECT name FROM data WHERE {condition}")

    assert f"Write the number without quotes, which is {number} for " in refused
    assert ask(_ITEMS, f"SELECT name FROM data WHERE {right}") == names


def test_two_numbers_and_two_texts_can_be_compared(ask: Ask) -> None:
    asked = "SELECT name FROM data WHERE to_number(price) > to_number('1,000 €')"

    assert ask(_ITEMS, asked) == "Tea / Jar"
    assert ask(_ITEMS, "SELECT name FROM data WHERE price > '1,000 €'") == "Tea / Jar"
    assert ask(_ITEMS, "SELECT COUNT(*) FROM data WHERE unit_of(price) = '€'") == "4"
