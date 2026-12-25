"""What query_file makes of amounts for people, such as 1,200.50 € (BB-850, BB-858, BB-863).

SQLite takes 1,200.50 for 1 and says nothing about it, so a wrong answer looks like a right one.
"""

from __future__ import annotations

import re
from collections.abc import Callable

import pytest

from hachi.tools import _table_questions

Ask = Callable[..., str]

_BANK = (
    "day,type,amount,fee\n"
    "1,credit,500.00,1.00\n"
    '2,debit,"1,200.50",2.00\n'
    "3,credit,900.00,1.50\n"
    '4,debit,"2,300.00",2.50\n'
)
_BOOK = 'month,income,spent\nJan,900 €,"1,200 €"\nFeb,950 €,"1,100 €"\n'
_BOTH = "day,amount\n8x,5\n9x,6\n"  # Its days are texts, and those of the other file are numbers.
_WITHOUT = "REPLACE(amount, ',', '')"
_PHONES = 'phone,price\n0170 1234567,950\n0151 7654321,"1,200"\n'
_NORTH = 'item,region,price\na,N,900\nb,N,1000\nc,S,"1,200"\nd,S,"3,500"\n'


def _count_right(ask: Ask, amounts: dict[str, float], decimal: str = "") -> None:
    """Check what ``to_number`` reads in each of the *amounts*, one for each line of a file."""
    table = "a\tb\n" + "".join(f"{amount}\tx\n" for amount in amounts)
    sign = f", '{decimal}'" if decimal else ""
    call = f"to_number(split_part(text, '\t', 1){sign})"

    unit = "unit_of(split_part(text, '\t', 1))"
    answer = ask(table, f"SELECT '=' || {call}, {unit} AS unit FROM lines WHERE number > 1")

    read = [row.partition(" |")[0] for row in answer.split(" / ")]
    assert read == [f"={float(number)}" for number in amounts.values()]


def test_an_amount_is_read_as_it_is_written(ask: Ask) -> None:
    _count_right(
        ask,
        {
            "950": 950,
            "1,200": 1200,
            "1,200.50": 1200.5,
            "12,34,567.50": 1234567.5,
            "1.200,50 €": 1200.5,
            "1 200": 1200,
            "1\u202f200,75": 1200.75,
            "1'200.50": 1200.5,
            "Rs.12,500": 12500,
            "Rs. 950": 950,
            "$-5.00": -5,
            "-$5.00": -5,
            "\u22125": -5,
            "5-": -5,
            "(1,200.00)": -1200,
            "1,200.00 DR": -1200,
            "500 CR": 500,
            "7%": 7,
            "0,5": 0.5,
        },
    )


def test_a_point_after_a_currency_divides_no_thousands(ask: Ask) -> None:
    """BB-863: every amount in rupees was one that could be read in two ways."""
    table = 'item,price\na,Rs.950\nb,"Rs.12,500"\n'

    assert ask(table, "SELECT SUM(to_number(price)), MAX(price) FROM data") == "13450 | Rs.12,500"


@pytest.mark.parametrize(
    ("decimal", "amounts"),
    [
        (",", {"1.200": 1200, "1,200": 1.2, "1.200,-": 1200, "950": 950}),
        (".", {"1.200": 1.2, "1,200": 1200, "1.200 €": 1.2}),
    ],
)
def test_a_question_can_say_what_the_decimal_sign_is(
    ask: Ask, decimal: str, amounts: dict[str, float]
) -> None:
    _count_right(ask, amounts, decimal)


def test_a_text_without_a_number_is_named_and_not_counted(ask: Ask) -> None:
    table = 'item,price\na,"1,200"\nb,on request\nc,n/a\nd,300\n'

    answer = ask(table, "SELECT SUM(to_number(price)), COUNT(to_number(price)) FROM data")

    assert answer.startswith("1500 | 2 / to_number found no number in")
    assert "'on request'" in answer
    assert "'n/a'" not in answer


@pytest.mark.parametrize(
    ("table", "sql", "answer"),
    [
        (_BANK, "SELECT day FROM data ORDER BY amount DESC LIMIT 1", "4"),
        (_BANK, "SELECT day, amount FROM data ORDER BY 2 DESC LIMIT 1", "4 | 2,300.00"),
        (_BANK, "SELECT day FROM data ORDER BY type, amount DESC", "3 / 1 / 4 / 2"),
        (_BANK, "SELECT day, amount AS a FROM data ORDER BY a LIMIT 1", "1 | 500.00"),
        (_BANK, "SELECT day, RANK() OVER (ORDER BY amount) FROM data WHERE day = 2", "2 | 1"),
        (_BANK, "SELECT MAX(amount), MIN(d.amount) FROM data d", "2,300.00 | 500.00"),
        (_BANK, "SELECT day, MAX(amount) FROM data GROUP BY type", "3 | 900.00 / 4 | 2,300.00"),
        (_BANK, "SELECT day FROM data WHERE amount > 1000", "2 / 4"),
        (_BANK, "SELECT day FROM data WHERE 1000 < amount", "2 / 4"),
        (_BANK, "SELECT day FROM data WHERE amount <= '1000.50'", "1 / 3"),
        (_BANK, "SELECT day FROM data WHERE amount BETWEEN 600 AND 1500", "2 / 3"),
        (_BANK, "SELECT day FROM data WHERE amount IN (500, 1200.5)", "1 / 2"),
        (_BANK, "SELECT SUM(CASE WHEN amount > 1000 THEN 1 END) FROM data", "2"),
        (_BANK, "SELECT SUM(amount - fee) FROM data WHERE type = 'credit'", "1397.5"),
        (
            _BANK,
            "SELECT SUM(amount IS NULL), COUNT(amount), MAX(LENGTH(amount)) FROM data",
            "0 | 4 | 8",
        ),
        (_BANK, "SELECT SUM(CAST(REPLACE(amount, ',', '') AS REAL)) FROM data", "4900.5"),
        (_BANK, "SELECT day FROM data WHERE LENGTH(amount) > 6 AND amount <> 5", "2 / 4"),
        (_BANK, "SELECT day FROM data WHERE type = 'credit' AND amount > 600", "3"),
        (_BANK, "SELECT day FROM data WHERE type = 'credit' ORDER BY amount DESC", "3 / 1"),
        (_BANK, "SELECT day FROM data ORDER BY day DESC LIMIT 1", "4"),
        (_BANK, "SELECT day FROM data WHERE CAST(substr(day, 1, 1) AS INTEGER) = 4", "4"),
        (
            _BANK,
            "SELECT day, ROW_NUMBER() OVER (ORDER BY amount ROWS 1 PRECEDING) FROM data",
            "1 | 1 / 3 | 2 / 2 | 3 / 4 | 4",
        ),
        (
            _BANK,
            "SELECT SUM(CASE WHEN amount LIKE '%,%' THEN 0 ELSE amount END) FROM data",
            "1400",
        ),
        (_BANK, f"SELECT day FROM data ORDER BY CAST({_WITHOUT} AS REAL) DESC LIMIT 1", "4"),
        (_BANK, f"SELECT day FROM data WHERE {_WITHOUT} + 0 > 1500", "4"),
        (_BANK, f"SELECT day FROM data WHERE 0 + {_WITHOUT} > 1500", "4"),
        (_NORTH, "SELECT MAX(price) FROM data WHERE region = 'N'", "1000"),
        (_NORTH, "SELECT MAX(price) FROM data WHERE region = 'S'", "3,500"),
        (_NORTH, "SELECT MAX(CAST(price AS TEXT)) FROM data", "3,500"),
        (_NORTH, "SELECT item FROM data ORDER BY CAST(price AS TEXT) DESC LIMIT 1", "d"),
        (_PHONES, "SELECT MAX(phone), MAX(price) FROM data", "0170 1234567 | 1,200"),
        (_PHONES, "SELECT MIN(phone) FROM data", "0151 7654321"),
        ("item,price\na,950\nb,1 200\nc,12 500\n", "SELECT MAX(price) FROM data", "12 500"),
        ("n,price\na,(500)\nb,(1 200)\nc,300\n", "SELECT n FROM data ORDER BY price", "b / a / c"),
        ("n,change\na,-9.00 €\nb,-5.00 €\n", "SELECT MAX(change) FROM data", "-5.00 €"),
        ("n,price\na,n/a\nb,950 €\nc,80 €\n", "SELECT MIN(price) FROM data", "80 €"),
        ("n;price\na;1.200\nb;950\nc;1.500,5\n", "SELECT n FROM data WHERE price > 1200", "c"),
        ("n;price\na;562,125\nb;562,2\n", "SELECT n FROM data WHERE price = 562.125", "a"),
        ('n,price\na,"1,200"\nb,1200\n', "SELECT COUNT(*) FROM data GROUP BY price", "2"),
        ("who,phone\na,0170 1234\nb,0151 765432\n", "SELECT who FROM data ORDER BY phone", "b / a"),
        ("who,phone\na,0170 1234\nb,0151 765432\n", "SELECT MAX(phone) FROM data", "0170 1234"),
        (
            "who,zip\na,01067\nb,10115\nc,80331\n",
            "SELECT who FROM data WHERE zip >= '10000' AND zip < '20000'",
            "b",
        ),
        (
            "n,v\na,1.10.0\nb,2.0.0\nc,1.10.1\n",
            "SELECT MAX(version) FROM (SELECT v AS version FROM data)",
            "2.0.0",
        ),
    ],
)
def test_amounts_have_the_order_of_their_numbers(
    ask: Ask, table: str, sql: str, answer: str
) -> None:
    assert ask(table, sql) == answer


_SPLIT = "SUM(CASE WHEN type = 'credit' THEN {0} ELSE -{0} END)"
_PAID = 'day,amount\n1,(300.00)\n2,"(1,200.50)"\n3,"2,000.00"\n'


@pytest.mark.parametrize(
    ("table", "sql", "place", "fixed", "answer"),
    [
        (_BANK, f"SELECT {_SPLIT.format('amount')} FROM data", "amount", "", "-2100.5"),
        (_BANK, "SELECT SUM(IIF(day > 2, amount, 0)) FROM data", "amount", "", "3200"),
        (
            _BANK,
            "SELECT SUM(IIF(type = 'credit', amount, -amount)) FROM data",
            "amount",
            "",
            "-2100.5",
        ),
        (
            _BANK,
            "SELECT SUM(CASE type WHEN 'debit' THEN amount WHEN 'x' THEN amount END) FROM data",
            "amount",
            "",
            "3500.5",
        ),
        (
            _BANK,
            "SELECT day, TRIM(amount) - fee FROM data WHERE day = 2",
            "TRIM(amount)",
            "to_number(amount)",
            "2 | 1198.5",
        ),
        (_BANK, "SELECT day FROM data WHERE 0 + amount > 1000", "amount", "", "2 / 4"),
        (
            _BOOK,
            "SELECT month, income - spent AS saved FROM data",
            "income - spent",
            "",
            "Jan | -300 / Feb | -150",
        ),
        (
            _BANK,
            "SELECT SUM(CAST(COALESCE(d.amount, 0) AS REAL)) FROM data d",
            "d.amount",
            "",
            "4900.5",
        ),
        (_BANK, "SELECT SUM(NULLIF(amount, '')) FROM data", "amount", "", "4900.5"),
        (_BANK, "SELECT day FROM data ORDER BY amount + 0 DESC LIMIT 1", "amount", "", "4"),
        (_BANK, "SELECT day FROM data ORDER BY (amount) * 1 LIMIT 1", "amount", "", "1"),
        (_BANK, "SELECT SUM(a) FROM (SELECT amount AS a FROM data)", "amount", "", "4900.5"),
        (_BOOK, "SELECT SUM(income - spent) FROM data", "income - spent", "", "-450"),
        (_BANK, "SELECT ROUND(MAX(amount), 1) FROM data", "amount", "", "2300"),
        (_BANK, "SELECT MAX(COALESCE(amount, 0)) FROM data", "amount", "", "2300"),
        (_BANK, "SELECT MAX(CASE WHEN day < 4 THEN amount END) FROM data", "amount", "", "1200.5"),
        (
            _BANK,
            "SELECT type FROM data GROUP BY 1 HAVING MAX(amount) > 1000",
            "amount",
            "",
            "debit",
        ),
        (_BANK, "SELECT day FROM data WHERE COALESCE(amount, 0) > 1000", "amount", "", "2 / 4"),
        (_BANK, "SELECT day FROM data WHERE amount > CAST('1000' AS REAL)", "amount", "", "2 / 4"),
        (_BANK, "SELECT day FROM data WHERE amount > (fee) * 600", "amount", "", "2 / 4"),
        (
            _BANK,
            "SELECT type, MAX(amount) FROM data GROUP BY type ORDER BY 2 DESC LIMIT 1",
            "amount",
            "",
            "debit | 2300",
        ),
        (
            _BANK,
            "SELECT type, MAX(amount) AS amount FROM data GROUP BY 1 ORDER BY amount DESC LIMIT 1",
            "MAX(amount)",
            "to_number(MAX(amount))",
            "debit | 2300",
        ),
        (
            _BANK,
            f"SELECT day, {_WITHOUT} AS a FROM data ORDER BY a DESC LIMIT 1",
            _WITHOUT,
            "to_number(amount)",
            "4 | 2300",
        ),
        (
            _BANK,
            f"SELECT day FROM (SELECT day, {_WITHOUT} AS a FROM data) WHERE a > 1000",
            "WHERE a",
            "WHERE to_number(a)",
            "2 / 4",
        ),
        (_BANK, f"SELECT MAX({_WITHOUT}) FROM data", _WITHOUT, "to_number(amount)", "2300"),
        (
            _BANK,
            f"SELECT day FROM data WHERE {_WITHOUT} > 1000",
            _WITHOUT,
            "to_number(amount)",
            "2 / 4",
        ),
        (
            _BANK,
            "SELECT SUM(CAST(REPLACE(REPLACE(amount, ',', ''), '.', '') AS REAL)) FROM data",
            "REPLACE(REPLACE(amount, ',', ''), '.', '')",
            "to_number(amount)",
            "4900.5",
        ),
        (
            _PAID,
            "SELECT SUM(-CAST(REPLACE(REPLACE(amount, '(', ''), ')', '') AS REAL)) FROM data",
            "-CAST(REPLACE(REPLACE(amount, '(', ''), ')', '') AS REAL)",
            "to_number(amount)",
            "499.5",
        ),
        (
            _BANK,
            "SELECT day, printf('%.2f', fee * 600) AS a FROM data ORDER BY a DESC LIMIT 1",
            "ORDER BY a",
            "ORDER BY to_number(a)",
            "4 | 1500.00",
        ),
        (
            _BANK,
            "SELECT day, amount + 0 FROM data UNION ALL SELECT 5, 9 ORDER BY amount + 0 LIMIT 1",
            "amount + 0",
            "to_number(amount)",
            "5 | 9",
        ),
    ],
)
def test_a_wrong_order_or_sum_is_refused_with_a_way_out(
    ask: Ask, table: str, sql: str, place: str, fixed: str, answer: str
) -> None:
    """Each refusal names to_number, and the question with it gets the right answer."""
    refused = ask(table, sql)

    assert refused.startswith("Error: ")
    assert "Use to_number(" in refused
    names = place.split(" - ")
    fixed = fixed or " - ".join(f"to_number({name})" for name in names)
    assert ask(table, sql.replace(place, fixed)) == answer


def test_a_part_of_a_text_is_refused_beside_a_number(ask: Ask) -> None:
    refused = ask(_BANK, "SELECT day FROM data WHERE substr(type, 1, 1) = 4")

    assert "CAST(substr(...) AS INTEGER)" in refused


def test_a_file_whose_name_has_no_quotes_is_looked_at_too(ask: Ask) -> None:
    """The look asked for a table that is called csv, failed, and nobody noticed."""
    sql = "SELECT COUNT(*) FROM data.csv WHERE CAST(amount AS REAL) > 600"

    assert "'1,200.50' as a number" in ask(_BANK, sql)
    assert ask(_BANK, sql.replace("CAST(amount AS REAL)", "to_number(amount)")) == "3"


def test_an_amount_that_can_be_read_in_two_ways_is_not_guessed(ask: Ask) -> None:
    table = "item,price\na,1.200 €\nb,950 €\n"

    refused = ask(table, "SELECT SUM(to_number(price)) FROM data")

    assert "Use to_number(..., ',') if '1.200 €' is 1200, or to_number(..., '.') if it" in refused
    assert ask(table, "SELECT SUM(to_number(price, ',')) FROM data") == "2150"
    assert ask(table, "SELECT SUM(to_number(price, '.')) FROM data") == "951.2"
    assert "before the decimals, '.' or ','" in ask(
        table, "SELECT SUM(to_number(price, 'q')) FROM data"
    )


def test_the_same_text_can_mean_two_numbers_in_two_files(ask: Ask) -> None:
    english = 'item,price\na,"1,200"\nb,"1,500.50"\n'
    german = "item;price\na;1,200\nb;1,5\n"
    sql = 'SELECT a.item FROM data a JOIN "de.csv" b ON a.item = b.item WHERE a.price > b.price'

    refused = ask(english, sql, de=german)

    assert "don't tell how to read '1,200'" in refused
    fixed = sql.replace("a.price", "to_number(a.price, '.')")
    fixed = fixed.replace("b.price", "to_number(b.price, ',')")
    assert ask(english, fixed, de=german) == "a / b"


def test_different_currencies_have_no_order(ask: Ask) -> None:
    table = 'item,price\na,"1,200 €"\nb,950 $\n'

    assert "ORDER BY compares the texts" in ask(table, "SELECT item FROM data ORDER BY price")


@pytest.mark.parametrize(
    ("sql", "answer"),
    [
        ('SELECT sku FROM data WHERE {} NOT IN (SELECT {} FROM "old.csv")', "C"),
        ('SELECT sku FROM "old.csv" WHERE {} NOT IN (SELECT DISTINCT {} FROM data)', "D"),
        ("SELECT sku FROM data n WHERE {} > (SELECT {} FROM \"old.csv\" WHERE sku = 'B')", "A"),
        ('SELECT n.sku FROM data n JOIN "old.csv" o ON {} = {} WHERE n.sku = o.sku', "A / B"),
    ],
)
def test_numbers_of_one_file_are_not_compared_with_amounts_of_another(
    ask: Ask, sql: str, answer: str
) -> None:
    """For SQLite, no text is a number, so each price in the other file was a new one."""
    new = "sku,price\nA,1200\nB,7.5\nC,4\n"
    old = 'sku,price\nA,"1,200.00"\nB,7.50 €\nD,3\n'
    names = ("n.price", "o.price") if "JOIN" in sql else ("price", "price")

    assert "Use to_number(" in ask(new, sql.format(*names), old=old)
    fixed = sql.format(*(f"to_number({name})" for name in names))
    assert ask(new, fixed, old=old) == answer


def test_equal_amounts_are_equal_in_each_way_to_write_them(ask: Ask) -> None:
    table = 'n,price\na,"1,200"\nb,1200.00\nc,"1,200 €"\nd,950\n'
    old = "n;price\na;1.200,00\nd;950,5\n"

    assert ask(table, "SELECT n FROM data WHERE price = 1200") == "a / b / c"
    assert ask(table, "SELECT price, COUNT(*) FROM data GROUP BY 1") == "950 | 1 / 1,200 | 3"
    assert ask(table, "SELECT COUNT(DISTINCT price) FROM data") == "2"
    both = "SELECT n, price FROM data WHERE n IN ('a', 'd') EXCEPT SELECT * FROM"
    assert ask(table, f'{both} "old.csv"', old=old) == "d | 950"


@pytest.mark.parametrize(
    ("sql", "part"),
    [
        ("SELECT strftime('%Y', day) AS y, SUM(n) FROM data WHERE {} = 2024 GROUP BY y", "y"),
        (
            "SELECT y, SUM(n) FROM ({}) WHERE {{}} IN (2024) GROUP BY y".format(
                "SELECT n, substr(day, 1, 4) AS y FROM data"
            ),
            "y",
        ),
        (
            "SELECT y, SUM(n) FROM ({}) WHERE {{}} <> 2025 GROUP BY y".format(
                "SELECT n, split_part(day, '-', 1) AS y FROM data"
            ),
            "y",
        ),
    ],
)
def test_a_part_of_a_text_is_no_number_under_another_name(ask: Ask, sql: str, part: str) -> None:
    """The question found no rows, because '2024' is never 2024."""
    table = "day,n\n2024-01-05,3\n2024-02-06,4\n2025-01-07,5\n"

    assert f"Use to_number({part})" in ask(table, sql.format(part))
    assert ask(table, sql.format(f"to_number({part})")) == "2024 | 7"
    assert ask(table, sql.format(part).replace("2024", "'2024'").replace("2025", "'2025'")) == (
        "2024 | 7"
    )


def test_an_amount_is_a_number_before_it_is_formatted(ask: Ask) -> None:
    assert "'1,200.50' as a number" in ask(_BANK, "SELECT printf('%.2f', amount) FROM data")
    one = "FROM data WHERE day = 2"
    assert ask(_BANK, f"SELECT printf('%.1f', to_number(amount)) {one}") == "1200.5"
    assert ask(_BANK, f"SELECT printf('%s paid', amount) {one}") == "1,200.50 paid"


def test_only_an_amount_that_was_paid_has_another_sign(ask: Ask) -> None:
    table = "day,amount\n1,500.00 CR\n2,80.50 CR\n3,200.00 DR\n"

    assert ask(table, "SELECT SUM(amount) FROM data WHERE day < 3") == "580.5"
    assert "'200.00 DR' as a number" in ask(table, "SELECT SUM(amount) FROM data")
    assert ask(table, "SELECT SUM(to_number(amount)) FROM data") == "380.5"


_BARE = (
    "CAST(REPLACE(REPLACE(REPLACE(REPLACE(amount, ',', ''), '(', ''), ')', ''), 'Dr', '') AS REAL)"
)
_WITH_A_MINUS = _BARE.replace("'(', ''", "'(', '-'")


@pytest.mark.parametrize(
    ("amounts", "sql", "answer"),
    [
        ('1,500.00\n2,"(1,200.00)"\n', f"SELECT SUM({_BARE}) FROM data", ""),
        ('1,500.00\n2,"1,200.00 Dr"\n', f"SELECT SUM({_BARE}) FROM data", ""),
        (
            "1,500.00 CR\n2,200.00 DR\n",
            "SELECT SUM(CASE WHEN amount LIKE '(%' THEN -amount ELSE amount END) FROM data",
            "",
        ),
        ("1,500.00\n2,200.00 Dr\n", "SELECT SUM(amount) FROM data", ""),
        (
            '1,500.00\n2,"(1,200.00)"\n',
            f"SELECT SUM(CASE WHEN amount LIKE '(%' THEN -1 ELSE 1 END * {_BARE}) FROM data",
            "-700",
        ),
        (
            '1,500.00\n2,"1,200.00 Dr"\n',
            f"SELECT SUM(IIF(amount LIKE '%Dr', -{_BARE}, {_BARE})) FROM data",
            "-700",
        ),
        ('1,500.00\n2,"(1,200.00)"\n', f"SELECT MAX(ABS({_BARE})) FROM data", "1200"),
        (
            '1,500.00\n2,"(1,200.00)"\n',
            f"SELECT SUM({_WITH_A_MINUS}) FROM data",
            "-700",
        ),
        ('1,500.00\n2,"(1,200.00)"\n', f"SELECT SUM({_BARE}) FROM data WHERE day = 1", "500"),
    ],
)
def test_a_payment_does_not_lose_its_sign(ask: Ask, amounts: str, sql: str, answer: str) -> None:
    """Without its brackets, each payment was added to the money that came in."""
    table = f"day,amount\n{amounts}"

    found = ask(table, sql)

    if answer:
        assert found == answer
    else:
        assert "Use to_number(amount), which is -" in found
        assert ask(table, "SELECT SUM(to_number(amount)) < 501 FROM data") == "1"


def test_a_number_can_begin_with_its_point(ask: Ask) -> None:
    table = "who,avg\na,.305\nb,.41\nc,-.2\n"

    assert ask(table, "SELECT SUM(avg), MAX(avg) FROM data") == "0.515 | 0.41"
    assert ask(table, "SELECT who FROM data WHERE avg > 0.3 ORDER BY avg") == "a / b"


def test_an_empty_text_is_below_each_amount(ask: Ask) -> None:
    assert ask(_BANK, "SELECT COUNT(*) FROM data WHERE amount > ''") == "4"
    assert ask(_BANK, "SELECT COUNT(*) FROM data WHERE amount <> ''") == "4"


def test_a_column_of_the_same_name_in_another_file_hides_nothing(ask: Ask) -> None:
    sql = 'SELECT SUM(a.amount) FROM data a JOIN "fees.csv" b ON a.day = b.day'

    assert "'1,200.50' as a number" in ask(_BANK, sql, fees="day,amount\n1,5\n2,6\n")
    longer = 'SELECT a.day FROM data a JOIN "fees.csv" b ON a.amount > b.amount'
    assert "The comparison with a number" in ask(_BANK, longer, fees="day,amount\n1,600\n")


def test_the_rows_of_two_files_are_sorted_together(ask: Ask) -> None:
    """In the first file, all amounts are numbers, and SQLite puts each text above each number."""
    both = 'SELECT day, amount FROM data UNION ALL SELECT day, amount FROM "more.csv"'
    small = "day,amount\n8,950\n9,80\n"

    assert "to_number(...)" in ask(small, f"{both} ORDER BY amount DESC LIMIT 1", more=_BANK)
    assert "to_number(...)" in ask(small, f"{both} ORDER BY 2 LIMIT 1", more=_BANK)
    assert "to_number(...)" in ask(small, f"SELECT day FROM ({both}) GROUP BY 1", more=_BOTH)
    fixed = both.replace("amount", "to_number(amount) AS amount")
    assert ask(small, f"{fixed} ORDER BY amount DESC LIMIT 1", more=_BANK) == "4 | 2300"


def test_a_look_that_takes_too_long_is_no_answer(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first row was shown, although nobody had looked at the amounts behind it."""
    monkeypatch.setattr(_table_questions, "MOST_SECONDS", 0.3)
    endless = "WITH n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n)"

    answer = ask(_BANK, f"{endless} SELECT fee + x, amount + x FROM n, data WHERE type = 'credit'")

    assert "took longer than 0.3 seconds" in answer


def test_a_comparison_does_not_hide_the_amounts_behind_it(ask: Ask) -> None:
    """The look at a value must leave it a text, or no row passes the comparison."""
    table = 'price,fee\n900 €,"1,200.00"\n950 €,"2,400.00"\n'

    assert "'1,200.00' as a number" in ask(table, "SELECT SUM(fee) FROM data WHERE price < 990")


@pytest.mark.parametrize("others", ["20.5 21.5", "0.7 0.25"])
def test_another_column_shows_that_a_point_is_before_decimals(ask: Ask, others: str) -> None:
    """BB-880: the file has semicolons, so 1.250 kg were taken for 1250."""
    first, second = others.split()
    table = f"sample;kilos;temp\na;1.250;{first}\nb;2.500;{second}\n"

    assert ask(table, "SELECT SUM(kilos) FROM data") == "3.75"
    assert ask(table, "SELECT sample FROM data WHERE kilos > 2") == "b"


@pytest.mark.parametrize("unit", ["", " kg"])
def test_three_digits_in_each_row_can_be_decimals(ask: Ask, unit: str) -> None:
    table = f"place;value\na;52.520{unit}\nb;50.735{unit}\n"

    refused = ask(table, "SELECT place FROM data WHERE value > 51")

    assert "to_number(value, ',') if '52.520" in refused
    assert "to_number(value, '.') if it is 52.52" in refused
    assert ask(table, "SELECT place FROM data WHERE to_number(value, '.') > 51") == "a"
    # One without a point shows that it divides the thousands.
    assert ask(f"{table}c;950{unit}\n", "SELECT MAX(to_number(value)) FROM data") == "52520"


_SCORES = "team,day,score\na,2024-01-05,10-9\nb,2024-01-06,2-3\nc,2025-02-07,9-1\n"


@pytest.mark.parametrize(
    ("sql", "part"),
    [
        ("SELECT team FROM data WHERE 2024 = strftime('%Y', day)", "strftime('%Y', day)"),
        (
            "SELECT SUM(CASE strftime('%m', day) WHEN 1 THEN 1 ELSE 0 END) FROM data",
            "strftime('%m', day)",
        ),
    ],
)
def test_a_part_of_a_text_is_refused_behind_a_number(ask: Ask, sql: str, part: str) -> None:
    """BB-885: 2024 is never '2024', so no row was found."""
    assert "CAST(strftime(...) AS INTEGER)" in ask(_SCORES, sql)
    assert ask(_SCORES, sql.replace(part, f"CAST({part} AS INTEGER)")) in ("a / b", "2")


def test_two_parts_of_a_text_are_compared_as_numbers(ask: Ask) -> None:
    """BB-885: 10 is above 9, but '10' isn't above '9'."""
    first, second = "split_part(score, '-', 1)", "split_part(score, '-', 2)"

    refused = ask(_SCORES, f"SELECT team FROM data WHERE {first} > {second}")

    assert "Use to_number(...)" in refused
    right = f"SELECT team FROM data WHERE to_number({first}) > to_number({second})"
    assert ask(_SCORES, right) == "a / c"
    assert ask(_SCORES, f"SELECT COUNT(*) FROM data WHERE {first} = {second}") == "0"
    years = "split_part(day, '-', 1) > split_part('2024-01-01', '-', 1)"
    assert ask(_SCORES, f"SELECT team FROM data WHERE {years}") == "c"


@pytest.mark.parametrize("name", ["order", "Group", "from", "to", "limit", "check", "set", "price"])
def test_the_advice_for_a_column_named_like_an_sql_word_works(ask: Ask, name: str) -> None:
    """BB-890: "Use to_number(order)" was a syntax error."""
    table = f'id,{name}\n1,"1,200.50 €"\n2,950.00 €\n'

    refused = ask(table, f'SELECT SUM("{name}") FROM data')
    advice = re.search(r"Use (to_number\(.*?\))", refused)

    assert advice is not None
    assert ask(table, f"SELECT SUM({advice[1]}) FROM data") == "2150.5"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(price) FROM data",
        "SELECT SUM(to_number(price)) FROM data",
        "SELECT SUM(REPLACE(REPLACE(REPLACE(price, '$', ''), ' €', ''), ',', '')) FROM data",
        "SELECT SUM(to_number(REPLACE(REPLACE(REPLACE(price, '$', ''), '€', ''), ',', ''))) "
        'AS total FROM "data.csv"',
        "SELECT SUM(to_number(REPLACE(REPLACE(price, '$', ''), '€', ''))) AS total FROM data.csv",
    ],
)
def test_a_total_of_two_currencies_is_answered_with_a_question_that_works(
    ask: Ask, sql: str
) -> None:
    """BB-891: a model didn't know what "with unit_of(price) beside it" meant."""
    table = 'id,price\n1,"1,200.50 €"\n2,$950.00\n3,99.50 €\n'

    refused = ask(table, sql)
    question = re.search(r"SELECT unit_of.*? GROUP BY unit_of\(price\)", refused)
    condition = re.search(r"WHERE unit_of\(price\) = '.'", refused)

    assert "$ and €, which can't be added up" in refused
    assert question is not None
    totals = question[0].replace(" ... ", " FROM data ")
    assert ask(table, totals) == "$ | 950 / € | 1300"
    assert condition is not None
    assert ask(table, f"SELECT SUM(to_number(price)) FROM data {condition[0]}") == "1300"
