"""BB-988: the advice for dates that a question writes led to a wrong answer, or to more advice."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_EVENTS = (
    "event,user,created_at,amount\nlogin,ann,2026-02-27 09:15,3\nexport,bob,2026-02-27 18:40,5\n"
    "login,cem,2026-02-03 11:05,2\nlogin,dan,2025-11-28 08:00,4\nexport,eve,2025-12-01 16:20,6\n"
    "login,fay,2026-03-02 07:45,1\n"
)
_LEASES = (
    "flat,signed,ends\nA1,2024-01-10,2026-09-30\nA2,2024-05-02,2025-12-31\n"
    "B1,2024-08-20,2026-03-15\n"
)
_BIRTHDAYS = "name,birthday\nAnn,14.03.1985\nBen,02.11.1979\nCem,27.01.1992\n"
_BILL_OF_QUANTITIES = (
    "pos,text,qty,unit,delivery\n01.01.0010,Fence,1,psch,2026-03-02\n"
    "01.02.0030,Pipes,120,m,2026-03-20\n01.03.0020,Sand,35,m3,2026-03-09\n"
    "02.01.0010,Walls,50,m2,2026-04-01\n"
)
_CUSTOMERS = (
    "code,first,last,hired\n01-12-4711,Ann,Abel,2024-03-01\n02-05-1200,Ben,Bach,2023-07-15\n"
    "03-10-0815,Cem,Can,2025-01-01\n"
)
_TOOLS = "tool,version,released\ngit,2.44,2024-02-23\nnode,3.12,2024-01-09\nzig,3.9,2023-10-02\n"
_GROWTH = "product,version,released,old,new\nA,3.9,2025-03-05,120,95\nB,3.10,2025-06-20,80,130\n"


@pytest.mark.parametrize(
    ("table", "sql", "better", "row"),
    [
        pytest.param(
            _EVENTS,
            "SELECT user, strftime('%d.%m.%Y %H:%M', created_at) AS t FROM data "
            "WHERE created_at < '2026-03' ORDER BY t DESC LIMIT 1",
            "strftime('%Y-%m-%d %H:%M', created_at)",
            "bob | 27.02.2026 18:40",
            id="time",
        ),
        pytest.param(
            _EVENTS,
            "SELECT user, strftime('%m.%Y', created_at) AS m FROM data ORDER BY m, user LIMIT 1",
            "strftime('%Y-%m', created_at)",
            "dan | 11.2025",
            id="month",
        ),
        pytest.param(
            _BIRTHDAYS,
            "SELECT name, strftime('%d.%m.', to_date(birthday)) AS day FROM data "
            "ORDER BY day LIMIT 1",
            "strftime('%m-%d', to_date(birthday))",
            "Cem | 27.01.",
            id="birthday",
        ),
        pytest.param(
            _LEASES,
            "SELECT flat, strftime('%d.%m.%Y', signed) AS s, strftime('%d.%m.%Y', ends) AS e "
            "FROM data ORDER BY e LIMIT 1",
            "date(ends)",
            "A2 | 02.05.2024 | 31.12.2025",
            id="second date",
        ),
    ],
)
def test_the_advice_names_the_same_parts_of_the_right_date(
    ask: Ask, table: str, sql: str, better: str, row: str
) -> None:
    refused = ask(table, sql)

    assert f"sort and compare by {better}, " in refused
    assert ask(table, re.sub(r"ORDER BY \w+", f"ORDER BY {better}", sql)) == row


def test_a_month_is_compared_with_one_in_the_same_form(ask: Ask) -> None:
    count = "SELECT COUNT(*) FROM data WHERE strftime('{}', created_at) >= '{}'"

    refused = ask(_EVENTS, count.format("%m.%Y", "02.2026"))

    assert "by strftime('%Y-%m', created_at), which gives texts such as '2025-04'" in refused
    assert ask(_EVENTS, count.format("%Y-%m", "2026-02")) == "4"


def test_the_advice_for_a_date_that_sqlite_cannot_read_ends(ask: Ask) -> None:
    sql = "SELECT strftime('%d.%m.%Y', {}) FROM data WHERE name = 'Ann'"

    assert "such as '2026-02-28'. Give it to_date(birthday)." in ask(
        _BIRTHDAYS, sql.format("birthday")
    )
    assert ask(_BIRTHDAYS, sql.format("to_date(birthday)")) == "14.03.1985"


@pytest.mark.parametrize(
    ("table", "sql", "first"),
    [
        (
            _BILL_OF_QUANTITIES,
            "SELECT pos, qty || ' ' || unit AS amount FROM data ORDER BY pos",
            "01.01.0010 | 1 psch / 01.02.0030 | 120 m / 01.03.0020 | 35 m3 / 02.01.0010 | 50 m2",
        ),
        (
            _CUSTOMERS,
            "SELECT code, first || ' ' || last AS name FROM data ORDER BY code LIMIT 1",
            "01-12-4711 | Ann Abel",
        ),
        (
            _TOOLS,
            "SELECT version, strftime('%d.%m', released) AS day FROM data ORDER BY version LIMIT 1",
            "2.44 | 23.02",
        ),
    ],
)
def test_a_code_of_the_file_is_no_date_that_the_question_writes(
    ask: Ask, table: str, sql: str, first: str
) -> None:
    assert ask(table, sql) == first


@pytest.mark.parametrize(
    ("condition", "count"),
    [
        ("new - 100 >= -5", "2"),
        ("new - 100 >= + 5", "1"),
        ("new * 1.0 / old * 100 - 100 < -10", "1"),
        ("new - 100 > ~100", "2"),
        ("new - 100 < x'41'", "2"),
        ("old - 100 >= NOT 1", "1"),
    ],
)
def test_a_sign_before_a_number_belongs_to_it(
    ask: Ask, caplog: pytest.LogCaptureFixture, condition: str, count: str
) -> None:
    assert ask(_GROWTH, f"SELECT COUNT(*) FROM data WHERE {condition}") == count
    assert not caplog.records


@pytest.mark.parametrize(
    ("table", "sql", "rows"),
    [
        (
            _GROWTH.replace("released", "Date (UTC)"),
            "SELECT product || ' ' || old AS p FROM data ORDER BY \"Date (UTC)\"",
            "A 120 / B 80",
        ),
        (
            _GROWTH,
            "WITH time(t) AS (SELECT released FROM data) SELECT COUNT(*) || ' rows' FROM time",
            "2 rows",
        ),
    ],
)
def test_a_name_can_look_like_a_function(
    ask: Ask, caplog: pytest.LogCaptureFixture, table: str, sql: str, rows: str
) -> None:
    assert ask(table, sql) == rows
    assert not caplog.records


def test_an_order_behind_a_function_is_enough(ask: Ask) -> None:
    table = "name,version\napi,v2.0.0\nweb,v2.0.0-nightly\nauth,v1.10.0\nmail,v10.0.1\njob,v1.9.2\n"
    sql = "SELECT COUNT(*) FROM data WHERE REPLACE(version, 'v', '') COLLATE parts >= '2.0.0'"

    assert ask(table, sql) == "2"
