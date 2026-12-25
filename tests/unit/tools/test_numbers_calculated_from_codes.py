"""BB-1019: a share above 0.5 was refused, because it was counted from versions."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_HOSTS = (
    "host,env,version,ms\na,prod,3.9,1.5\nb,prod,3.10,2.5\nc,prod,3.9,0.5\n"
    "d,test,3.11,4.5\ne,test,3.9,3.5\nf,dev,3.10,2.25\n"
)


@pytest.mark.parametrize(
    ("question", "rows"),
    [
        (
            "SELECT env FROM (SELECT env, AVG(version = '3.9') AS share FROM data GROUP BY env) "
            "WHERE share > 0.5",
            "prod",
        ),
        (
            "SELECT env, AVG(version = '3.9') AS share FROM data GROUP BY env "
            "HAVING share BETWEEN 0.25 AND 0.55",
            "test | 0.5",
        ),
        (
            "SELECT env, SUM(CASE WHEN version = '3.9' THEN ms END) AS t FROM data GROUP BY env "
            "HAVING t >= 2.5",
            "test | 3.5",
        ),
        (
            "SELECT env, COUNT(DISTINCT version) AS k FROM data GROUP BY env HAVING k > 1.5 "
            "ORDER BY env",
            "prod | 2 / test | 2",
        ),
        (
            "SELECT env, SUM(CASE WHEN version = '3.9' THEN 1 ELSE 0 END) AS k FROM data "
            "GROUP BY env ORDER BY CAST(k AS REAL) DESC, env",
            "prod | 2 / test | 1 / dev | 0",
        ),
    ],
)
def test_a_number_is_compared_with_a_number(ask: Ask, question: str, rows: str) -> None:
    assert ask(_HOSTS, question) == rows


@pytest.mark.parametrize(
    "question",
    [
        "SELECT host FROM data WHERE version = 3.10",
        "WITH t AS (SELECT host, version AS v FROM data) SELECT host FROM t WHERE v = 3.10",
        "SELECT env, MAX(version) AS v FROM data GROUP BY env HAVING v >= 3.10",
        "SELECT host FROM (SELECT host, TRIM(version) AS v FROM data) WHERE v IN (3.10, 3.9)",
        "SELECT host FROM (SELECT host, version AS v FROM data) WHERE 3.10 = v",
    ],
)
def test_a_code_without_quotes_is_still_refused(ask: Ask, question: str) -> None:
    assert "Write it as a text" in ask(_HOSTS, question)
