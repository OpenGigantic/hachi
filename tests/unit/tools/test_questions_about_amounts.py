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
