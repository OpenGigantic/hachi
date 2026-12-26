"""What query_file makes of amounts with a unit, such as 2.5 kg and 90 min (BB-873).

SQLite takes "1,200 km" for 1 and sorts "9 kg" above "10 kg", and says nothing about it.
"""

from __future__ import annotations

import re
from collections.abc import Callable

import pytest

Ask = Callable[..., str]

_LOADS = "item,weight\na,9 kg\nb,10 kg\nc,2.5 kg\n"
_MIXED = "item,weight\na,2 kg\nb,500 g\nc,1.5 kg\n"
_TIGHT = "item,weight\na,2kg\nb,500g\nc,1.5kg\n"
_MONEY = 'n,price\na,"1,200 €"\nb,$950\nc,800 €\n'


@pytest.mark.parametrize(
    ("table", "sql", "answer"),
    [
        (_LOADS, "SELECT item, weight FROM data ORDER BY weight DESC LIMIT 1", "b | 10 kg"),
        (_LOADS, "SELECT MAX(weight), MIN(weight) FROM data", "10 kg | 2.5 kg"),
        (_LOADS, "SELECT COUNT(*) FROM data WHERE weight >= 9", "2"),
        (_LOADS, "SELECT COUNT(*) FROM data WHERE weight >= '9 kg'", "2"),
        (_LOADS, "SELECT SUM(to_number(weight)) FROM data", "21.5"),
        ('t,d\na,"1,200 km"\nb,950 km\n', "SELECT SUM(to_number(d)) FROM data", "2150"),
        ("t;d\na;1.200,5 m²\nb;85,0 m²\n", "SELECT SUM(to_number(d)) FROM data", "1285.5"),
        ("t,d\na,-3 °C\nb,12 °C\nc,9 °C\n", "SELECT t FROM data ORDER BY d", "a / c / b"),
        ("t,d\na,1 hr\nb,12 hrs\nc,9 hours\n", "SELECT t FROM data ORDER BY d", "a / c / b"),
        ("t,d\na,5 km/h\nb,12 km/h\n", "SELECT MAX(d) FROM data", "12 km/h"),
        ("t,d\na,$12\nb,9 USD\n", "SELECT SUM(to_number(d)) FROM data", "21"),
    ],
)
def test_amounts_with_one_unit_go_by_their_value(
    ask: Ask, table: str, sql: str, answer: str
) -> None:
    assert ask(table, sql) == answer


@pytest.mark.parametrize("table", [_MIXED, _TIGHT])
def test_units_of_the_same_kind_are_converted(ask: Ask, table: str) -> None:
    """2 kg and 500 g were 502, and 500 g was the heaviest item."""
    assert ask(table, "SELECT item FROM data ORDER BY weight DESC") == "a / c / b"
    assert ask(table, "SELECT SUM(to_number(weight, 'kg')) FROM data") == "4"
    assert ask(table, "SELECT SUM(to_number(weight, 'g')) FROM data") == "4000"
    assert ask(table, "SELECT COUNT(*) FROM data WHERE weight > '1 kg'") == "2"
    by_unit = "SELECT unit_of(weight) AS u, SUM(to_number(weight)) FROM data GROUP BY u ORDER BY u"
    assert ask(table, by_unit) == "g | 500 / kg | 3.5"


@pytest.mark.parametrize("table", [_MIXED, _TIGHT])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(weight) FROM data",
        "SELECT SUM(to_number(weight)) FROM data",
        "SELECT item FROM data ORDER BY to_number(weight) DESC LIMIT 1",
        "SELECT SUM(to_number(weight)) FROM data WHERE weight LIKE '%g'",
        "SELECT COUNT(*) FROM data WHERE weight > 100",
    ],
)
def test_different_units_are_not_added_up(ask: Ask, table: str, sql: str) -> None:
    refused = ask(table, sql)

    assert refused.startswith("Error: weight has amounts in g and kg.")
    assert "Use to_number(weight, 'kg'), which converts all of them" in refused


_THREE_CURRENCIES = "region,amount\nN,€1200.00\nN,$500.00\nS,£300.00\nS,€2480.00\nS,$90.00\n"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(to_number(amount)) AS total_dollar_euro FROM data"
        " WHERE unit_of(amount) = '$' OR unit_of(amount) = '€'",
        "SELECT SUM(to_number(amount)) FROM data WHERE unit_of(amount) IN ('$', '€')",
        "SELECT SUM(to_number(amount)) FROM data WHERE unit_of(amount) <> '$'",
        "SELECT MAX(to_number(amount)) FROM data WHERE unit_of(amount) IS NOT NULL",
        "SELECT region, SUM(to_number(amount)) AS total, unit_of(amount) AS unit FROM data"
        " GROUP BY region ORDER BY unit, total DESC",
        "SELECT region, SUM(CASE WHEN unit_of(amount) <> '$' THEN to_number(amount) END)"
        " FROM data GROUP BY region",
        "SELECT SUM(to_number(amount)) OVER (PARTITION BY region), unit_of(amount) FROM data"
        " ORDER BY unit_of(amount)",
        "SELECT SUM(n) FROM (SELECT to_number(amount) AS n FROM data"
        " WHERE unit_of(amount) IN ('$', '€'))",
    ],
)
def test_unit_of_does_not_allow_adding_up_two_currencies(ask: Ask, sql: str) -> None:
    """BB-900: a question with unit_of anywhere was trusted, and dollars and euros added up."""
    refused = ask(_THREE_CURRENCIES, sql)

    assert refused.startswith("Error: amount has amounts in $ and £ and €")


@pytest.mark.parametrize(
    ("sql", "answer"),
    [
        (
            "SELECT unit_of(amount), AVG(to_number(amount)) FROM data GROUP BY 1 ORDER BY 2",
            "$ | 295 / £ | 300 / € | 1840",
        ),
        (
            "SELECT SUM(CASE WHEN amount LIKE '€%' THEN to_number(amount) END),"
            " SUM(CASE WHEN amount LIKE '$%' THEN to_number(amount) END) FROM data",
            "3680 | 590",
        ),
        (
            "SELECT SUM(to_number(amount)) FILTER (WHERE unit_of(amount) = '$') FROM data",
            "590",
        ),
        (
            "SELECT region, unit_of(amount) AS u, SUM(to_number(amount)) AS total FROM data"
            " WHERE unit_of(amount) <> '£' GROUP BY region, u ORDER BY total",
            "S | $ | 90 / N | $ | 500 / N | € | 1200 / S | € | 2480",
        ),
        (
            "SELECT DISTINCT unit_of(amount) AS u, SUM(to_number(amount))"
            " OVER (PARTITION BY unit_of(amount)) AS total FROM data ORDER BY total",
            "£ | 300 / $ | 590 / € | 3680",
        ),
        (
            "SELECT SUM(to_number(amount)) FROM data WHERE unit_of(amount) = '€' AND region = 'S'",
            "2480",
        ),
    ],
)
def test_sums_of_one_currency_each_are_answered(ask: Ask, sql: str, answer: str) -> None:
    assert ask(_THREE_CURRENCIES, sql) == answer


def test_units_can_be_kept_apart_by_a_part_of_the_text(ask: Ask) -> None:
    by_part = "SELECT split_part(weight, ' ', 2) AS u, SUM(to_number(weight)) FROM data GROUP BY u"

    assert ask(_MIXED, by_part) == "g | 500 / kg | 3.5"
    assert ask(_TIGHT, by_part).startswith("Error: weight has amounts in g and kg.")


def test_units_that_a_question_removes_itself_are_not_added_up(ask: Ask) -> None:
    bare = "CAST(REPLACE(REPLACE(weight, ' kg', ''), ' g', '') AS REAL)"
    grams = f"CASE WHEN weight LIKE '%kg' THEN {bare} * 1000 ELSE {bare} END"

    refused = ask(_MIXED, f"SELECT SUM({bare}) FROM data")

    assert "Use to_number(weight, 'kg'), which converts all of them" in refused
    assert ask(_MIXED, f"SELECT SUM({grams}) FROM data") == "4000"
    assert ask(_MIXED, f"SELECT SUM({bare}) FROM data WHERE weight LIKE '%kg'") == "3.5"
    # These texts only have the letters of a unit.
    for word in ("glass%", "%king%"):
        of_some = f"SELECT SUM({bare}) FROM data WHERE item NOT LIKE '{word}'"
        assert "to_number(weight, 'kg')" in ask(_MIXED, of_some)


def test_the_advice_can_be_followed(ask: Ask) -> None:
    table = "item,Net weight\na,2 kg\nb,500 g\n"
    refused = ask(table, 'SELECT SUM(to_number("Net weight")) FROM data')
    advised = re.search(r"Use (to_number\(.*?\)),", refused)

    assert advised is not None
    assert ask(table, f"SELECT SUM({advised[1]}) FROM data") == "2.5"


def test_amounts_of_two_files_in_two_currencies_are_not_sorted(ask: Ask) -> None:
    both = 'SELECT price FROM data UNION ALL SELECT price FROM "us.csv" ORDER BY price'
    refused = ask("n,price\na,1200 €\nb,950 €\n", both, us="n,price\nc,$80\nd,$70\n")

    assert refused.startswith("Error: price has amounts in $ and €")


def test_a_question_for_one_unit_needs_no_conversion(ask: Ask) -> None:
    kilos = "SELECT SUM(to_number(weight)) FROM data WHERE weight LIKE '%kg'"

    assert ask(_MIXED, kilos) == "3.5"
    assert ask(_MONEY, "SELECT SUM(to_number(price)) FROM data WHERE price LIKE '%€%'") == "2000"
    assert ask(_MONEY, "SELECT to_number('5')") == "5"


def test_different_currencies_get_a_total_each(ask: Ask) -> None:
    """Nobody but the user knows an exchange rate, so the advice names no factor."""
    refused = ask(_MONEY, "SELECT SUM(to_number(price)) FROM data")
    each = "SELECT unit_of(price) AS u, SUM(to_number(price)) FROM data GROUP BY u ORDER BY u"

    assert refused.startswith("Error: price has amounts in $ and €")
    assert "GROUP BY unit_of(price)" in refused
    assert "factor" not in refused
    assert ask(_MONEY, each) == "$ | 950 / € | 2000"


def test_two_columns_can_have_a_unit_each(ask: Ask) -> None:
    table = "here,there\n5 €,$7\n10 €,$9\n"

    assert ask(table, "SELECT SUM(to_number(here)), SUM(to_number(there)) FROM data") == "15 | 16"


@pytest.mark.parametrize(
    "cells",
    [
        ("iPhone 15", "Pixel 9", "iPhone 8"),
        ("7 Oak Ave", "12 Main St", "5 Elm Rd"),
        ("2nd", "1st", "10th"),
        ("7 G", "12 H", "3 G"),
        ("3C", "12A", "12H"),
        ("Room 9", "Room 12", "Room 3"),
        ("7 Samurai", "12 Monkeys", "9 Songs"),
        ("3 m", "20 ms", "4 m"),
        ("5 mg", "2 Mg", "7 mg"),
        ("9 am", "10 am", "5 pm"),
        ("1.10b", "1.1b", "1.9b"),
    ],
)
def test_texts_with_a_number_stay_texts(ask: Ask, cells: tuple[str, ...]) -> None:
    """They keep the order of texts, and none is lost if the question keeps spellings apart."""
    table = "\n".join(["name", *cells, cells[0].upper()]) + "\n"

    in_order = ask(table, "SELECT name FROM data ORDER BY name")
    assert in_order == " / ".join(sorted([*cells, cells[0].upper()]))
    assert ask(table, "SELECT COUNT(DISTINCT name COLLATE BINARY) FROM data") == str(
        len({*cells, cells[0].upper()})
    )


def test_an_address_has_no_number(ask: Ask) -> None:
    answer = ask("place\n12 Main St\n7 Oak Ave\n", "SELECT SUM(to_number(place)) FROM data")

    assert "to_number found no number in '12 Main St', '7 Oak Ave'" in answer


@pytest.mark.parametrize(
    ("written", "unit"),
    [
        ("{} K\u010d", "CZK"),
        ("{} z\u0142", "PLN"),
        ("R$ {}", "BRL"),
        ("US$ {}", "$"),
        ("A${}", "AUD"),
        ("AUD {}", "AUD"),
        ("{} SEK", "SEK"),
        ("Fr. {}", "CHF"),
        ("Rs. {}/-", "\u20b9"),
        ("{} \u5186", "JPY"),
        ("RM{}", "MYR"),
    ],
)
def test_amounts_in_many_currencies_are_read(ask: Ask, written: str, unit: str) -> None:
    """BB-886: the dearest was 950, because no currency but the largest was known."""
    prices = ["1,200.00", "950.00", "12,500.00"]
    cells = [written.replace("{}", price) for price in prices]
    table = "item,price\n" + "".join(f'{i},"{cell}"\n' for i, cell in enumerate(cells))

    assert ask(table, "SELECT item FROM data ORDER BY price DESC") == "2 / 0 / 1"
    assert ask(table, "SELECT SUM(to_number(price)) FROM data") == "14650"
    assert ask(table, "SELECT DISTINCT unit_of(price) FROM data") == unit


@pytest.mark.parametrize("written", ["IDR {}", "{} IDR", "Rp {}", "INR {}", "SEK {}", "{} CZK"])
def test_an_amount_in_any_currency_is_above_zero(ask: Ask, written: str) -> None:
    """BB-939: IDR ends like DR, which stands beside what was paid."""
    table = f"item,price\na,{written.format('480.50')}\nb,{written.format('90.25')}\n"

    assert ask(table, "SELECT SUM(to_number(price)) FROM data") == "570.75"
    assert ask(table, "SELECT item FROM data ORDER BY price DESC LIMIT 1") == "a"


@pytest.mark.parametrize("word", ["Try", "aud", "Pen", "mad", "Box", "ALL"])
def test_a_word_beside_a_number_is_no_currency(ask: Ask, word: str) -> None:
    table = f"item,note\na,10 {word}\nb,9 {word}\n"

    assert ask(table, "SELECT MAX(note) FROM data") == f"9 {word}"


_RECIPE = 'item,amount\nflour,500 g\nmilk,2 l\nsugar,"1,200 g"\nwater,3 l\n'


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM data",
        "SELECT AVG(amount) FROM data",
        "SELECT SUM(CAST(amount AS REAL)) FROM data",
        "SELECT SUM(REPLACE(REPLACE(amount, ' g', ''), ' l', '')) FROM data",
        "SELECT SUM(to_number(amount)) FROM data",
        "SELECT SUM(to_number(REPLACE(REPLACE(amount, ' g', ''), ' l', ''))) FROM data",
        "SELECT SUM(to_number(RTRIM(amount, ' gl'))) FROM data",
    ],
)
def test_grams_and_liters_are_not_added_up(ask: Ask, sql: str) -> None:
    """BB-892: 500 g, 2 l, and 1,200 g were 506 together."""
    refused = ask(_RECIPE, sql)
    advice = "SELECT unit_of(amount), SUM(to_number(amount)) FROM data GROUP BY unit_of(amount)"

    assert "amount has amounts in g and l, which can't be added up" in refused
    assert advice.replace(" FROM data ", " ... ") in refused
    assert ask(_RECIPE, advice) == "g | 1700 / l | 5"


@pytest.mark.parametrize(
    ("table", "sql", "right"),
    [
        (_RECIPE, "SELECT SUM(amount) FROM data WHERE amount LIKE '% l'", "5"),
        (_RECIPE, "SELECT SUM(to_number(amount)) FROM data WHERE amount LIKE '% g'", "1700"),
        (_RECIPE, "SELECT item FROM data WHERE amount = '2 l'", "milk"),
        (_RECIPE, "SELECT COUNT(DISTINCT amount) FROM data", "4"),
        (_RECIPE, "SELECT MIN(amount) FROM data", "1,200 g"),
        (_MONEY, "SELECT SUM(price) FROM data WHERE price LIKE '8% €'", "800"),
    ],
)
def test_a_question_about_one_of_the_units_is_answered(
    ask: Ask, table: str, sql: str, right: str
) -> None:
    assert ask(table, sql) == right


def test_the_advice_for_one_of_two_currencies_works(ask: Ask) -> None:
    refused = ask(_MONEY, "SELECT SUM(price) FROM data WHERE price LIKE '%€'")

    assert "Use to_number(price), which is 1200 for '1,200 €'." in refused
    euros = "SELECT SUM(to_number(price)) FROM data WHERE price LIKE '%€'"
    assert ask(_MONEY, euros) == "2000"
    highest = ask(_MONEY, "SELECT MAX(price) FROM data")
    assert "to_number(price) with WHERE unit_of(price) = '€'" in highest
    assert ask(_MONEY, "SELECT MAX(to_number(price)) FROM data WHERE unit_of(price) = '€'") == (
        "1200"
    )
