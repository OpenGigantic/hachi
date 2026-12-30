"""Questions that name a unit, a currency, or the sign before the decimals."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_STOCK = 'item,weight\nRice,"1.250 kg"\nSalt,"800 g"\nFlour,"3.000 kg"\n'
_FARES = 'id,fare\n1,"100 USD"\n2,"50 EUR"\n3,"120 USD"\n4,"100 EUR"\n'
_HOTELS = "id,price\n1,¥100\n2,$50\n3,¥120\n"
_TASKS = "id,spent\n1,2 h\n2,45 m\n3,30 m\n"
_LISTINGS = 'item,price\nA,"$1,200.50 USD"\nB,$950.00 USD\nC,$85.00 USD\n'


@pytest.mark.parametrize(
    "ways", ["", ", '.'", ", 'kg'"], ids=["nothing", "only the sign", "only the unit"]
)
def test_the_advice_about_an_unclear_weight_leads_to_the_answer(ask: Ask, ways: str) -> None:
    """BB-948: each of two calls was refused with the advice to write the other one."""
    refused = ask(_STOCK, f"SELECT SUM(to_number(weight{ways})) FROM data")
    wanted = "to_number(weight, 'kg', '.')"

    assert refused.startswith("Error: ")
    assert ways != ", '.'" or f"Use {wanted}" in refused
    assert ways != ", 'kg'" or "to_number(..., 'kg', '.') if it is 1.25" in refused
    assert ask(_STOCK, f"SELECT SUM({wanted}) FROM data") == "5.05"


@pytest.mark.parametrize(
    ("call", "rows"),
    [
        ("to_number(weight, '.', 'kg')", "3 / 1.25 / 0.8"),
        ("to_number(weight, 'g', '.')", "3000 / 1250 / 800"),
        ("to_number(weight, 'kg', ',')", "3000 / 1250 / 0.8"),
    ],
)
def test_the_sign_and_the_unit_can_have_any_order(ask: Ask, call: str, rows: str) -> None:
    assert ask(_STOCK, f"SELECT {call} AS n FROM data ORDER BY n DESC") == rows


@pytest.mark.parametrize("ways", ["'kg', 'g'", "'.', ','", "'.', 'foo'"])
def test_two_values_of_one_kind_are_refused(ask: Ask, ways: str) -> None:
    refused = ask(_STOCK, f"SELECT to_number(weight, {ways}) FROM data")

    assert "For both, write to_number(price, 'kg', '.')" in refused


@pytest.mark.parametrize(
    ("table", "condition", "name", "rows"),
    [
        (_FARES, "unit_of(fare) = '{}'", ("USD", "$"), "2"),
        (_FARES, "unit_of(fare) IN ('{}')", ("EUR", "€"), "2"),
        (_FARES, "CASE unit_of(fare) WHEN '{}' THEN 1 END", ("USD", "$"), "2"),
        (_HOTELS, "unit_of(price) = '{}'", ("JPY", "¥"), "2"),
        (_TASKS, "unit_of(spent) = '{}'", ("hours", "h"), "1"),
        (_TASKS, "unit_of(spent) = '{}'", ("m", "min"), "2"),
    ],
)
def test_another_name_of_a_unit_is_corrected(
    ask: Ask, table: str, condition: str, name: tuple[str, str], rows: str
) -> None:
    """BB-949: there seemed to be no fare in USD, because unit_of gives $ for it."""
    sql = "SELECT COUNT(*) FROM data WHERE " + condition

    assert f"unit_of(...) gives '{name[1]}' for these amounts" in ask(table, sql.format(name[0]))
    assert ask(table, sql.format(name[1])) == rows


def test_the_name_is_corrected_before_the_sum(ask: Ask) -> None:
    sql = (
        "SELECT SUM(to_number(fare) * CASE WHEN unit_of(fare) = '{}' THEN 1.1 ELSE 1 END) FROM data"
    )

    assert "Write '€' there" in ask(_FARES, sql.format("EUR"))
    assert ask(_FARES, sql.format("€")) == "385"


@pytest.mark.parametrize(
    "total",
    [
        "SUM(CASE WHEN unit_of(fare) = '€' THEN to_number(fare) * 1.1 ELSE to_number(fare) END)",
        "SUM(ROUND(to_number(fare) * CASE unit_of(fare) WHEN '€' THEN 1.1 WHEN '$' THEN 1 END, 2))",
        "SUM(to_number(fare) * CASE WHEN fare LIKE '%EUR' THEN 1.1 ELSE 1 END)",
        "SUM(to_number(fare) * IIF(unit_of(fare) = '€', 1.1, 1))",
    ],
)
def test_a_sum_with_a_given_rate_is_answered(ask: Ask, total: str) -> None:
    """BB-951: a rate from the user was no way to get one total."""
    assert ask(_FARES, f"SELECT {total} FROM data") == "385"


def test_a_table_of_rates_is_a_conversion(ask: Ask) -> None:
    sql = (
        "WITH rates AS (SELECT '€' AS unit, 1.1 AS rate UNION ALL SELECT '$', 1) "
        "SELECT SUM(to_number(fare) * rate) FROM data JOIN rates ON unit = unit_of(fare)"
    )

    assert ask(_FARES, sql) == "385"


@pytest.mark.parametrize(
    "total",
    [
        "SUM(to_number(fare) * id)",
        "SUM(to_number(fare) * 1.1)",
        "SUM(CASE WHEN unit_of(fare) <> '£' THEN to_number(fare) END)",
        "SUM(CASE WHEN unit_of(fare) IN ('$', '€') THEN to_number(fare) * id END)",
        "SUM(CASE WHEN unit_of(fare) IN ('$', '€') THEN to_number(fare) END), COUNT(*)",
    ],
)
def test_a_sum_without_a_rate_for_each_currency_is_refused(ask: Ask, total: str) -> None:
    assert "fare has amounts in $ and €" in ask(_FARES, f"SELECT {total} FROM data")


@pytest.mark.parametrize("name", ["GBP", "kg", "none"])
def test_a_unit_that_no_amount_has_is_answered(ask: Ask, name: str) -> None:
    assert ask(_FARES, f"SELECT COUNT(*) FROM data WHERE unit_of(fare) = '{name}'") == "0"


def test_a_price_can_have_a_sign_and_a_code(ask: Ask) -> None:
    """BB-950: $950.00 USD came before $1,200.50 USD, and neither could be added up."""
    assert ask(_LISTINGS, "SELECT SUM(to_number(price)) FROM data") == "2235.5"
    assert ask(_LISTINGS, "SELECT item FROM data ORDER BY price DESC") == "A / B / C"


@pytest.mark.parametrize(
    ("amount", "unit"),
    [("$5 CAD", "CAD"), ("€5 EUR", "€"), ("¥500 CNY", "CNY"), ("$5 EUR", ""), ("€5 CAD", "")],
)
def test_the_code_says_which_dollar_it_is(ask: Ask, amount: str, unit: str) -> None:
    assert ask(f"id,price\n1,{amount}\n", "SELECT unit_of(price) FROM data").strip() == unit


@pytest.mark.parametrize(
    ("condition", "count"),
    [
        ("unit_of(fare) IN ('$', 'USD')", "2"),
        ("unit_of(fare) IN ('EUR', '€')", "2"),
        ("unit_of(fare) = '€' OR unit_of(fare) = 'EUR'", "2"),
        ("(unit_of(fare) = '€') OR (unit_of(fare) = 'EUR' AND id > 0)", "2"),
        ("CASE unit_of(fare) WHEN '$' THEN 1 WHEN 'USD' THEN 1 END", "2"),
        ("unit_of(fare) <> 'CHF'", "4"),
        ("unit_of(fare) = 'CHF'", "0"),
        ("unit_of(fare) = 'CAD'", "0"),
    ],
)
def test_a_second_name_of_a_currency_does_no_harm(ask: Ask, condition: str, count: str) -> None:
    """BB-965: both names in one list were refused, and for CHF the advice was to write $."""
    assert ask(_FARES, f"SELECT COUNT(*) FROM data WHERE {condition}") == count


@pytest.mark.parametrize(
    "counts",
    [
        "COUNT(*) FILTER (WHERE {}), COUNT(*) FILTER (WHERE {})",
        "SUM({}), SUM({})",
        "SUM(CASE WHEN {} THEN 1 END), SUM(CASE WHEN {} THEN 1 END)",
        "{}, {}",
        "(SELECT COUNT(*) FROM data WHERE {}), (SELECT COUNT(*) FROM data WHERE {})",
    ],
)
@pytest.mark.parametrize("units", [("$", "USD"), ("USD", "$")])
def test_two_counts_for_one_currency_are_a_mistake(
    ask: Ask, counts: str, units: tuple[str, str]
) -> None:
    """There were two fares in $ and none in USD, which is the same."""
    conditions = (f"unit_of(fare) = '{unit}'" for unit in units)
    refused = ask(_FARES, f"SELECT {counts.format(*conditions)} FROM data")

    assert "so 'USD' is none of its values" in refused


@pytest.mark.parametrize(
    "condition",
    [
        "(unit_of(price) = '€' AND shop = 'A') OR (unit_of(price) = 'EUR' AND shop = 'B')",
        "unit_of(price) = 'EUR' OR (shop = 'A' AND unit_of(price) = '€')",
    ],
)
def test_a_second_name_with_its_own_condition_loses_rows(ask: Ask, condition: str) -> None:
    """BB-1057: the 80 euros of shop B were missing without a word."""
    table = "shop,price\nA,EUR 100.00\nA,EUR 250.50\nB,EUR 80.00\nB,USD 70.00\n"
    sql = f"SELECT SUM(to_number(price)) FROM data WHERE {condition}"

    assert "so 'EUR' is none of its values" in ask(table, sql)
    assert ask(table, sql.replace("'EUR'", "'€'")) == "430.5"


def test_a_unit_in_two_ways_does_no_harm(ask: Ask) -> None:
    count = "SELECT COUNT(*) FROM data WHERE unit_of(weight) IN ('kg', 'KG')"

    assert ask(_STOCK, count) == "2"


def test_a_sign_alone_can_be_another_dollar(ask: Ask) -> None:
    table = _FARES.replace("EUR", "$").replace("USD", "$")

    refused = ask(table, "SELECT COUNT(*) FROM data WHERE unit_of(fare) = 'CAD'")
    assert "gives '$' for these amounts" in refused


_ORDERS = "country,cur,price\nDE,EUR,€100\nUS,USD,$100\nDE,EUR,€3.80\n"
_NUMBER = "to_number(price)"


@pytest.mark.parametrize(
    "total",
    [
        f"SUM(CASE WHEN country = 'DE' THEN {_NUMBER} * 1.19 ELSE {_NUMBER} END)",
        f"SUM({_NUMBER} * IIF(country = 'DE', 1.19, 1))",
        f"SUM({_NUMBER} * CASE country WHEN 'DE' THEN 1.19 ELSE 1 END)",
    ],
)
def test_a_tax_is_no_exchange_rate(ask: Ask, total: str) -> None:
    """BB-966: a factor for each country counted as one for each currency."""
    for where in ("", "WHERE unit_of(price) IN ('€', '$')", "WHERE cur IN ('EUR', 'USD')"):
        assert "amounts in $ and €" in ask(_ORDERS, f"SELECT {total} FROM data {where}")


@pytest.mark.parametrize(
    "total",
    [
        f"SUM(CASE WHEN cur = 'EUR' THEN {_NUMBER} * 1.1 ELSE {_NUMBER} END)",
        f"SUM({_NUMBER} * IIF(unit_of(price) = '€', 1.1, 1))",
        f"SUM({_NUMBER} * CASE WHEN price LIKE '€%' THEN 1.1 ELSE 1 END)",
        f"SUM({_NUMBER} * CASE WHEN SUBSTR(price, 1, 1) = '€' THEN 1.1 ELSE 1 END)",
    ],
)
def test_a_rate_by_currency_is_a_conversion(ask: Ask, total: str) -> None:
    where = "WHERE unit_of(price) IN ('€', '$')"

    assert ask(_ORDERS, f"SELECT {total} FROM data {where}") == "214.18"
