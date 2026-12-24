"""BB-850: SQLite takes 1,200.50 for 1, so a question that would calculate with it is refused."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.core.storage import CheckpointManager
from hachi.tools import _table_questions
from hachi.tools.file_query import register_file_query

Ask = Callable[..., str]

_BANK = (
    "day,type,amount,fee\n"
    "1,credit,500.00,1.00\n"
    '2,debit,"1,200.50",2.00\n'
    "3,credit,900.00,1.50\n"
    '4,debit,"2,300.00",2.50\n'
)
_BOOK = 'month,income,spent\nJan,900 €,"1,200 €"\nFeb,950 €,"1,100 €"\n'
_NORTH = 'item,region,price\na,N,900\nb,N,1000\nc,S,"1,200"\nd,S,"3,500"\n'


@pytest.fixture
def ask(tmp_path: Path) -> Ask:
    """Ask the tool about a table, and return what is below the names of its columns."""
    rules = tmp_path / "permissions.og"
    rules.write_text(generate_permissions_og("guided", custom_paths=[str(tmp_path)]), "utf-8")
    registry = ToolRegistry()
    register_file_query(registry, PermissionGate(rules), CheckpointManager(tmp_path / "undo"))

    def _ask(table: str, sql: str, **others: str) -> str:
        for name, text in {"data": table, **others}.items():
            (tmp_path / f"{name}.csv").write_text(text, "utf-8")
        arguments = {"path": str(tmp_path / "data.csv"), "sql": sql}
        answer = str(registry.execute(ToolCall(id="1", name="query_file", input=arguments)))
        if answer.startswith("Error"):
            return answer
        rows = answer.split("\n\n", 1)[1].splitlines()[1:]
        return " / ".join(rows[: next(n for n, row in enumerate(rows) if row.startswith("("))])

    return _ask


@pytest.mark.parametrize(
    ("table", "sql"),
    [
        (_BANK, "SELECT SUM(CASE WHEN type = 'credit' THEN amount ELSE -amount END) FROM data"),
        (
            _BANK,
            "SELECT SUM(CASE type WHEN 'debit' THEN amount WHEN 'x' THEN amount END) FROM data",
        ),
        (_BANK, "SELECT SUM(IIF(type = 'credit', amount, -amount)) FROM data"),
        (_BANK, "SELECT SUM(CAST(COALESCE(d.amount, 0) AS REAL)) FROM data d"),
        (_BANK, "SELECT day FROM data ORDER BY amount + 0 DESC LIMIT 1"),
        (_BANK, "SELECT SUM(a) FROM (SELECT amount AS a FROM data)"),
        (_BOOK, "SELECT SUM(income - spent) FROM data"),
        (_BOOK, "SELECT month, income - spent AS saved FROM data"),
        (_NORTH, "SELECT MAX(price) FROM data WHERE region = 'N'"),
        ("item,price\na,950\nb,1 200\nc,12 500\n", "SELECT MAX(price) FROM data"),
        ("item,price\na,(500)\nb,(1 200)\nc,300\n", "SELECT MIN(price) FROM data"),
        ("item,change\na,-9.00 €\nb,-5.00 €\n", "SELECT MAX(change) FROM data"),
    ],
)
def test_each_place_with_a_misread_amount_is_refused(ask: Ask, table: str, sql: str) -> None:
    """Only one place for each function and column was looked at."""
    assert "Remove the separators first" in ask(table, sql)


@pytest.mark.parametrize(
    ("table", "sql", "answer"),
    [
        (_BANK, "SELECT SUM(amount - fee) FROM data WHERE type = 'credit'", "1397.5"),
        (_BANK, "SELECT SUM(CASE WHEN amount LIKE '%,%' THEN 0 ELSE amount END) FROM data", "1400"),
        (
            _BANK,
            "SELECT SUM(amount IS NULL), COUNT(amount), MAX(LENGTH(amount)) FROM data",
            "0 | 4 | 8",
        ),
        (_BANK, "SELECT SUM(CAST(REPLACE(amount, ',', '') AS REAL)) FROM data", "4900.5"),
        (_NORTH, "SELECT MAX(price) FROM data WHERE region = 'S'", "3,500"),
        (_NORTH, "SELECT MAX(CAST(price AS TEXT)) FROM data", "900"),
        (
            "who,phone\na,0170 1234567\nb,0151 765432\n",
            "SELECT MAX(phone) FROM data",
            "0170 1234567",
        ),
        ("who,phone\na,555 123 456\nb,444 999 111\n", "SELECT MIN(phone) FROM data", "444 999 111"),
    ],
)
def test_a_right_answer_is_given(ask: Ask, table: str, sql: str, answer: str) -> None:
    assert ask(table, sql) == answer


def test_codes_beside_amounts_do_not_hide_them(ask: Ask) -> None:
    table = 'phone,price\n0170 1234567,950\n0151 7654321,"1,200"\n'

    assert "MAX(...) compares the texts" in ask(table, "SELECT MAX(phone), MAX(price) FROM data")
    assert ask(table, "SELECT MAX(phone) FROM data") == "0170 1234567"


def test_a_column_of_the_same_name_in_another_file_hides_nothing(ask: Ask) -> None:
    sql = 'SELECT SUM(a.amount) FROM data a JOIN "fees.csv" b ON a.day = b.day'

    assert "'1,200.50' as a number" in ask(_BANK, sql, fees="day,amount\n1,5\n2,6\n")


def test_a_look_that_takes_too_long_is_no_answer(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first row was shown, although nobody had looked at the amounts behind it."""
    monkeypatch.setattr(_table_questions, "MOST_SECONDS", 0.3)
    endless = "WITH n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n)"

    answer = ask(_BANK, f"{endless} SELECT fee + x, amount + x FROM n, data WHERE type = 'credit'")

    assert "took longer than 0.3 seconds" in answer


_WITHOUT = "REPLACE(amount, ',', '')"


@pytest.mark.parametrize(
    ("sql", "advice"),
    [
        ("SELECT day FROM data ORDER BY amount DESC LIMIT 1", "ORDER BY compares the texts"),
        ("SELECT day, amount AS a FROM data ORDER BY type, a", "ORDER BY compares the texts"),
        (
            "SELECT day, ROW_NUMBER() OVER (ORDER BY amount ROWS 1 PRECEDING) FROM data",
            "ORDER BY compares the texts",
        ),
        ("SELECT day FROM data WHERE amount > 1000", "The comparison with a number compares"),
        ("SELECT day FROM data WHERE amount <= '1000.50'", "The comparison with a number"),
        ("SELECT day FROM data WHERE amount BETWEEN 600 AND 1500", "The comparison with a number"),
        ("SELECT SUM(CASE WHEN amount > 1000 THEN 1 END) FROM data", "The comparison with a"),
        (
            f"SELECT day FROM (SELECT day, {_WITHOUT} AS a FROM data) WHERE a > 1000",
            "The comparison with a number",
        ),
        ("SELECT day, TRIM(amount) - TRIM(fee) FROM data", "doesn't read the amount '1,200.50'"),
        ("SELECT day FROM data ORDER BY (amount) * 1", "doesn't read the amount '1,200.50'"),
        (f"SELECT day FROM data WHERE {_WITHOUT} > 1000", "CAST(REPLACE(...) AS INTEGER)"),
        ("SELECT day FROM data WHERE substr(type, 1, 1) = 4", "CAST(substr(...) AS INTEGER)"),
    ],
)
def test_amounts_in_the_order_of_their_letters_are_refused(ask: Ask, sql: str, advice: str) -> None:
    """BB-858: '950' was above '1,200', and each text is above each number."""
    assert advice in ask(_BANK, sql)


@pytest.mark.parametrize(
    ("table", "sql", "answer"),
    [
        (_BANK, "SELECT day FROM data WHERE type = 'credit' ORDER BY amount DESC", "3 / 1"),
        (_BANK, f"SELECT day FROM data ORDER BY CAST({_WITHOUT} AS REAL) DESC LIMIT 1", "4"),
        (_BANK, f"SELECT day FROM data WHERE {_WITHOUT} + 0 > 1500", "4"),
        (_BANK, f"SELECT day FROM data WHERE 0 + {_WITHOUT} > 1500", "4"),
        (_BANK, "SELECT day FROM data WHERE type = 'credit' AND amount > 600", "3"),
        (_BANK, "SELECT day FROM data ORDER BY day DESC LIMIT 1", "4"),
        (_BANK, "SELECT day FROM data WHERE LENGTH(amount) > 6 AND amount <> 5", "2 / 4"),
        (_BANK, "SELECT day FROM data WHERE CAST(substr(day, 1, 1) AS INTEGER) = 4", "4"),
        (_NORTH, "SELECT item FROM data ORDER BY CAST(price AS TEXT) DESC LIMIT 1", "a"),
        ("who,phone\na,0170 1234\nb,0151 765432\n", "SELECT who FROM data ORDER BY phone", "b / a"),
        (
            "who,zip\na,01067\nb,10115\nc,80331\n",
            "SELECT who FROM data WHERE zip >= '10000' AND zip < '20000'",
            "b",
        ),
    ],
)
def test_a_right_order_is_kept(ask: Ask, table: str, sql: str, answer: str) -> None:
    assert ask(table, sql) == answer


def test_a_comparison_does_not_hide_the_amounts_behind_it(ask: Ask) -> None:
    """The look at a value must leave it a text, or no row passes the comparison."""
    table = 'price,fee\n900 €,"1,200.00"\n950 €,"2,400.00"\n'

    assert "Remove the separators" in ask(table, "SELECT SUM(fee) FROM data WHERE price < 990")
