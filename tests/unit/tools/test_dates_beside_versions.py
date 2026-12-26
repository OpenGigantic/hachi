"""BB-919: a text in quotes is only a date where the question compares it with one."""

from __future__ import annotations

import time

import pytest

from hachi.tools._table_questions import QueryError, Source, ask

_RELEASES = """id,version,due
1,2.4.9,28.02.2026
2,2.4.10,03.04.2026
3,2.4.10,15.01.2027
4,ABC,20.03.2026
"""
_ISO = "id,version,due\n1,2.4.9,2026-02-28\n2,2.4.10,2026-04-03\n3,2.4.10,2027-01-15\n"


def _ask(text: str, sql: str) -> list[str]:
    rows = ask(Source(text, "csv", ("data",)), sql).split("\n\n", 1)[1].splitlines()[1:]
    return rows[: next(n for n, row in enumerate(rows) if row.startswith(("(", "No rows")))]


@pytest.mark.parametrize("text", [_RELEASES, _ISO], ids=["28.02.2026", "2026-02-28"])
@pytest.mark.parametrize(
    "condition",
    [
        "version = '2.4.10'",
        "'2.4.10' = version",
        "version IN ('2.4.10', '3.0.1')",
        "version LIKE '2.4.10'",
        "version NOT LIKE '2.4.9' AND version <> 'ABC'",
        "COALESCE(version, '-') = '2.4.10'",
        "upper(version) = '2.4.10'",
        "CASE version WHEN '2.4.10' THEN 1 ELSE 0 END = 1",
    ],
)
def test_a_version_in_quotes_is_no_date(text: str, condition: str) -> None:
    """The refusal said to write '2010-04-02' instead, and then no row was found."""
    sql = f"SELECT id FROM data WHERE {condition} AND due <> '' ORDER BY id"

    assert _ask(text, sql) == ["2", "3"]


def test_a_date_in_the_form_that_the_question_makes_stays() -> None:
    sql = "SELECT id FROM data WHERE strftime('%d.%m.%Y', to_date(due)) = '28.02.2026'"

    assert _ask(_RELEASES, sql) == ["1"]


def test_a_date_in_a_label_stays() -> None:
    label = "SELECT 'since ' || '01.03.2026' || ': ' || COUNT(*) FROM data"

    assert _ask(_RELEASES, f"{label} WHERE to_date(due) >= '2026-03-01'") == ["since 01.03.2026: 3"]


@pytest.mark.parametrize(
    "condition",
    [
        "to_date(due) = '28.02.2026'",
        "'28.02.2026' = to_date(due)",
        "to_date(due) IN ('28.02.2026')",
        "strftime('%Y-%m-%d', to_date(due)) = '28.02.2026'",
        "to_date(due) <= date('28.02.2026')",
        # The LIKE keeps the texts of one column, and once it kept this date as well.
        "to_date(due) <= '28.02.2026' AND version LIKE '2.4%'",
    ],
)
def test_a_date_in_another_form_beside_a_date_is_refused(condition: str) -> None:
    with pytest.raises(QueryError, match=r"so write '2026-02-28' instead of '28\.02\.2026'"):
        _ask(_RELEASES, f"SELECT id FROM data WHERE {condition}")


def test_a_search_for_a_text_hides_no_misread_date() -> None:
    """``strftime`` can't read 28.02.2026, so nothing was in February."""
    sql = "SELECT COUNT(*) FROM data WHERE due LIKE '%2026' AND strftime('%m', {}) = '02'"

    with pytest.raises(QueryError, match=r"Use to_date\(due\)"):
        _ask(_RELEASES, sql.format("due"))
    assert _ask(_RELEASES, sql.format("to_date(due)")) == ["1"]


def test_names_in_quotes_take_no_time() -> None:
    """Each name made the search for the second value of ``to_date`` seven times slower."""
    names = " AND ".join(['"id" = "id"'] * 10)
    sql = f"""SELECT id FROM data WHERE to_date("due") > '2026-01-01' AND paid > 0 AND {names}"""
    start = time.process_time()

    rows = _ask("id,due,paid\n1,28.02.2026,03/12/2025\n2,28.03.2026,03/11/2025\n", sql)

    assert rows == ["1", "2"]
    assert time.process_time() - start < 1
