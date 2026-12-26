"""Turns that run at the same time share one daily cap (BB-670)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import today_utc_str
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure

Boot = Callable[..., AgentSession]
PRICED = ("openai-compatible", "gpt-4o")
PRICE_OF_A_CALL = 0.0125  # 1,000 tokens each way on gpt-4o
LIST_ROLES = {"name": "list_roles", "input": {}}


def _read(query: str, *values: object) -> float:
    """Read a number as another process does, with a connection of its own."""
    with closing(sqlite3.connect(get_hachi_paths().sessions_db)) as connection:
        row = connection.execute(query, values).fetchone()
    return float(row[0]) if row else 0.0


def _ledger() -> float:
    return _read("SELECT total_cost_usd FROM daily_spend WHERE date = ?", today_utc_str())


def _saved_cost(session: AgentSession) -> float:
    return _read("SELECT total_cost_usd FROM sessions WHERE id = ?", session._session_id)


@pytest.fixture
def quiet(decoy: ModelServer) -> None:
    """Keep every call on this machine. The titles and facts of these chats don't matter."""


@pytest.mark.usefixtures("quiet")
def test_other_processes_see_the_cost_of_a_call_before_the_turn_ends(
    chosen: ModelServer, boot: Boot
) -> None:
    """BB-670: the ledger got a turn's cost at its end, so nobody else counted it."""
    configure(chosen, *PRICED)
    chosen.calls = [LIST_ROLES, {"name": "list_skills", "input": {}}]
    session, seen = boot(), []
    chosen.during_answer = lambda: seen.append((_ledger(), _saved_cost(session)))

    session.chat("Which roles exist?")

    costs = [n * PRICE_OF_A_CALL for n in range(3)]
    assert seen == [(pytest.approx(cost), pytest.approx(cost)) for cost in costs]


@pytest.mark.usefixtures("quiet")
def test_a_chat_counts_what_a_turn_that_still_runs_has_spent(
    chosen: ModelServer, boot: Boot
) -> None:
    """BB-670: each of several chats at once could spend nearly the whole daily cap."""
    configure(chosen, *PRICED)
    first = boot()
    configure(chosen, *PRICED, more="[limits]\nmax_daily_cost_usd = 0.02\n")
    second = boot()
    chosen.calls = [LIST_ROLES, {"name": "list_skills", "input": {}}]
    answers: list[str] = []

    def _chat_in_the_third_call() -> None:
        if len(chosen.chats) == 3:
            answers.append(second.chat("Hello"))

    chosen.during_answer = _chat_in_the_third_call
    first.chat("Which roles exist?")

    assert answers == [
        "[BUDGET LIMIT REACHED] daily cost cap reached (~$0.0250 >= $0.02). "
        "Raise `limits.max_daily_cost_usd`, then start a new session."
    ]
