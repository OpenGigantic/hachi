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


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT MAX(version), MIN(version) FROM data", "3.10 | 2.0"),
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
