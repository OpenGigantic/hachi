"""BB-970: MAX(version) goes by the parts of a version, but its result was compared as a text."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_TOOLS = "team,tool,version\nA,git,3.9\nA,uv,3.2\nB,npm,3.10\nB,vim,3.1\nC,zsh,2.0\n"
_BILL = "pos;text;n\n1.1;Aushub;1\n1.2;Beton;2\n1.9;Kies;4\n1.10;Stahl;8\n2.1;Dach;16\n"
_LATEST = "SELECT team, MAX(version) AS v FROM data GROUP BY team"
_IN_ORDER = "B | 3.10 / A | 3.9 / C | 2.0"


@pytest.mark.parametrize(
    ("sql", "advice", "rows"),
    [
        (f"{_LATEST} ORDER BY v DESC", "v", _IN_ORDER),
        (f"{_LATEST} ORDER BY 2 DESC", "2", _IN_ORDER),
        (f"{_LATEST} ORDER BY MAX(version) DESC", "MAX(version)", _IN_ORDER),
        (f"{_LATEST} HAVING MAX(version) >= '3.9'", "MAX(version)", "A | 3.9 / B | 3.10"),
        (f"{_LATEST} HAVING '3.9' < MAX(version)", "MAX(version)", "B | 3.10"),
        (f"SELECT team FROM ({_LATEST}) WHERE v > '3.9'", "v", "B"),
        ("SELECT tool FROM data WHERE TRIM(version) > '3.2'", "TRIM(version)", "git / npm"),
        (
            "SELECT COUNT(*) FROM data WHERE COALESCE(version, '0') BETWEEN '3.2' AND '3.10'",
            "COALESCE(version, '0')",
            "3",
        ),
    ],
)
def test_the_order_of_versions_is_kept(ask: Ask, sql: str, advice: str, rows: str) -> None:
    """Team B, with 3.10, wasn't among those that have at least 3.9."""
    refused = ask(_TOOLS, sql)

    assert f"behind it: {advice} COLLATE parts." in refused
    before, _, after = sql.rpartition(advice)
    assert ask(_TOOLS, f"{before}{advice} COLLATE parts{after}") == rows


_OF_A_TEAM = "(SELECT MAX(version) FROM data WHERE team = d.team)"
_BY_TEAM = "MAX(version) OVER (PARTITION BY team)"
_NOT_OLD = "MAX(version) FILTER (WHERE version <> '3.2')"


@pytest.mark.parametrize(
    ("sql", "advice", "rows"),
    [
        (
            "SELECT MAX(CASE WHEN team < 'C' THEN version END) FROM data",
            "CASE WHEN team < 'C' THEN version END",
            "3.10",
        ),
        (
            "SELECT MAX(IIF(team < 'C', version, '0')) FROM data",
            "IIF(team < 'C', version, '0')",
            "3.10",
        ),
        ("SELECT MAX(REPLACE(version, 'v', '')) FROM data", "REPLACE(version, 'v', '')", "3.10"),
        ("SELECT MAX('v' || version) FROM data", "'v' || version", "v3.10"),
        (f"SELECT tool FROM data d WHERE {_OF_A_TEAM} > '3.9'", _OF_A_TEAM, "npm / vim"),
        (f"SELECT tool FROM data ORDER BY {_BY_TEAM} DESC, tool LIMIT 1", _BY_TEAM, "npm"),
        (f"SELECT team FROM data GROUP BY team ORDER BY {_NOT_OLD} DESC", _NOT_OLD, "B / A / C"),
        (
            "SELECT tool FROM data WHERE '3.9' < CASE WHEN tool > 'a' THEN version END",
            "CASE WHEN tool > 'a' THEN version END",
            "npm",
        ),
        (f"WITH t(a, b) AS ({_LATEST}) SELECT a FROM t ORDER BY b DESC LIMIT 1", "b", "B"),
    ],
)
def test_each_place_where_the_order_matters_is_found(
    ask: Ask, sql: str, advice: str, rows: str
) -> None:
    """For team B, the highest version was 3.9 or 3.1, or there was a mistake near OVER."""
    refused = ask(_TOOLS, sql)

    assert f"behind it: {advice} COLLATE parts." in refused
    before, _, after = sql.rpartition(advice)
    assert ask(_TOOLS, f"{before}{advice} COLLATE parts{after}") == rows


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT MAX(version), MIN(version) FROM data", "3.10 | 2.0"),
        ("SELECT tool FROM data WHERE (team, version) > ('B', '3.9') ORDER BY 1", "npm / zsh"),
        ("SELECT tool, version <> '3.9' AS n FROM data ORDER BY n, tool LIMIT 1", "git | 0"),
        (
            "SELECT tool, COUNT(*) OVER (ORDER BY tool ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) "
            "AS n FROM data ORDER BY n, tool LIMIT 1",
            "git | 1",
        ),
        ("SELECT tool FROM data WHERE version = (SELECT MAX(version) FROM data)", "npm"),
        ("SELECT tool FROM data WHERE version >= '3.9' ORDER BY version", "git / npm"),
        ("SELECT tool FROM (SELECT tool, version AS v FROM data) WHERE v > '3.9'", "npm"),
        (f"{_LATEST} HAVING MAX(version) < '3'", "C | 2.0"),
        ("SELECT team, COUNT(version) AS n FROM data GROUP BY team ORDER BY n, team", None),
    ],
)
def test_other_questions_about_versions_are_answered(ask: Ask, sql: str, rows: str | None) -> None:
    assert ask(_TOOLS, sql) == (rows or "C | 1 / A | 2 / B | 2")


@pytest.mark.parametrize(
    ("rooms", "rows"),
    [
        (("1.10", "1.9", "B2", "Hall"), "git / npm / uv / zsh"),
        (("20.03.2025", "05.04.2024", "open", "24.12.2024"), None),
        (("9.30", "10.15", "8.45", "12.00"), None),
    ],
)
def test_other_texts_with_points_are_no_versions(
    ask: Ask, rooms: tuple[str, ...], rows: str | None
) -> None:
    """Room 1.10 beside version 3.10 was taken for a version."""
    tools = zip(("git,3.9", "npm,3.10", "uv,3.2", "zsh,2.0"), rooms, strict=True)
    table = "tool,version,room\n" + "".join(f"{tool},{room}\n" for tool, room in tools)

    answer = ask(table, "SELECT tool FROM (SELECT tool, room || '' AS r FROM data) ORDER BY r")

    assert "compares version letter by letter" not in answer
    assert rows is None or answer == rows


def test_the_column_with_the_lost_order_is_named(ask: Ask) -> None:
    table = "tool,version,host\ngit,3.9,10.0.0.9\nnpm,3.10,10.0.0.10\nuv,2.0,10.0.0.2\n"

    refused = ask(table, "SELECT tool FROM data ORDER BY host || ''")

    assert "SQLite compares host letter by letter, so '10.0.0." in refused


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT tool FROM data ORDER BY CAST(version AS REAL) DESC",
        "SELECT tool FROM data WHERE CAST(version AS FLOAT) >= 3.9",
        "SELECT MAX(CAST(version AS REAL)) FROM data",
    ],
)
def test_a_version_is_no_number(ask: Ask, sql: str) -> None:
    refused = ask(_TOOLS, sql)

    assert "as a number, 3.10 is 3.1, which is below 3.9" in refused


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT text FROM data WHERE pos IN (1.10)",
        "SELECT text FROM data WHERE pos NOT IN (1.2, 1.10)",
        "SELECT CASE pos WHEN 1.10 THEN 'a' ELSE 'b' END FROM data",
        "SELECT CASE pos WHEN '1.2' THEN 'a' WHEN 1.10 THEN 'c' END FROM data",
    ],
)
def test_a_place_in_a_list_needs_quotes(ask: Ask, sql: str) -> None:
    """For pos IN (1.10), the answer was the row of 1.1."""
    assert "Write it as a text: '1.10'" in ask(_BILL, sql)
    assert ask(_BILL, "SELECT text FROM data WHERE pos IN ('1.10')") == "Stahl"


def test_a_dash_among_versions_is_no_lost_order(ask: Ask) -> None:
    """BB-1049: the advice COLLATE parts put the dash above each version."""
    table = "team,version\nweb,-\nweb,v1.0.5\nops,v1.1.1\nops,v1.0.0\n"
    teams = "SELECT team FROM data GROUP BY team HAVING"

    assert ask(table, f"{teams} MAX(version) < 'v1.2.0' ORDER BY team") == "ops / web"
    assert ask(table, f"{teams} MIN(version) >= 'v1.0.2'") == "web"


def test_versions_beside_a_dash_still_lose_their_order(ask: Ask) -> None:
    table = "team,version\nweb,-\nops,3.10\nops,3.9\n"
    refused = ask(table, "SELECT team FROM data GROUP BY team HAVING MAX(version) >= '3.9'")
    assert "MAX(version) COLLATE parts" in refused


def test_a_dash_is_compared_as_before_beside_the_highest_version(ask: Ask) -> None:
    """BB-1059: the answer was refused, and the advice put the dash above 3.10."""
    table = "team,version\nweb,-\nweb,3.9\nops,3.10\nops,3.8\n"
    teams = "SELECT team FROM data GROUP BY team HAVING MAX(version)"

    assert ask(table, f"{teams} < '3.10'") == "web"
    assert ask(table, f"{teams} >= '3.10'") == "ops"
