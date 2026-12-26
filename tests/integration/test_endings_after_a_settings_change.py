"""BB-580: what ends or follows a session also reaches the turn that a settings change left behind.

A saved setting starts a new agent for each open session, and the turn that runs goes on in
the old one. Only the model is fake: it sends the first part of an answer, and then waits.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import (
    COST_OF_A_TURN,
    Gateway,
    World,
    run_gateway,
    set_tier,
    sql,
    wait_for_request,
)

FIRST_PART = "The first part."


@pytest.fixture
def held(world: World) -> Iterator[World]:
    """A world whose model sends the first part of an answer, and holds back the rest."""
    world.model.preamble = (FIRST_PART,)
    world.model.hold = threading.Event()
    yield world
    world.model.hold.set()


def _finish_answers(world: World) -> None:
    assert world.model.hold is not None
    world.model.hold.set()


def _ask(clients: ThreadPoolExecutor, gateway: Gateway, session_id: str) -> Future[httpx.Response]:
    """Send a message, and return once the first part of its answer has arrived."""
    seen = len(gateway.events(session_id))
    turn = clients.submit(gateway.post, session_id, "a question")
    for _attempt in range(1_000):
        if "text.stream.delta" in _names(gateway.events(session_id)[seen:]):
            return turn
        threading.Event().wait(0.02)
    raise AssertionError("the answer never started")


def _save_a_setting(gateway: Gateway) -> None:
    tier = {"permissions": {"tier": "guided"}}
    gateway.http.put("/config/permissions", json=tier).raise_for_status()


def _names(events: list[dict[str, Any]]) -> list[str]:
    return [event["event_type"] for event in events]


def _stop(gateway: Gateway, session_id: str) -> None:
    gateway.http.post(f"/sessions/{session_id}/interrupt").raise_for_status()


def _close(gateway: Gateway, session_id: str) -> None:
    gateway.http.delete(f"/sessions/{session_id}").raise_for_status()


@pytest.mark.parametrize("end", [_stop, _close])
@pytest.mark.parametrize("changes", [1, 2])
def test_an_ending_reaches_the_turn_that_runs(
    held: World, end: Callable[[Gateway, str], None], changes: int
) -> None:
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        session_id = gateway.open_session()
        turn = _ask(clients, gateway, session_id)
        for _change in range(changes):
            _save_a_setting(gateway)

        end(gateway, session_id)

        answer = turn.result(timeout=10).json()
        assert answer["outcome"] == "cancelled"
        assert FIRST_PART in answer["response"]
    assert len(held.model.requests) == 1
    [(saved,)] = sql("SELECT content FROM messages WHERE role = 'assistant'")
    assert FIRST_PART in saved


def test_a_stop_ends_a_turn_that_waits_for_an_approval(world: World, tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    set_tier("guided", allowed)
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        session_id = gateway.open_session()
        turn = clients.submit(gateway.call_tool, session_id, "read_file", path="/etc/x")
        wait_for_request(gateway)
        _save_a_setting(gateway)

        _stop(gateway, session_id)

        assert "[CANCELLED]" in turn.result(timeout=10)
    assert len(world.model.requests) == 1  # The model isn't asked again after a Stop.


def test_a_shutdown_saves_the_turn_that_runs(held: World) -> None:
    """The gateway used to cut the turn off, and nobody counted what it had cost."""
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        session_id = gateway.open_session()
        turn = _ask(clients, gateway, session_id)
        _save_a_setting(gateway)

        gateway.runtime.shutdown()

        answer = turn.result(timeout=10)
    assert answer.status_code == 200, answer.text
    assert answer.json()["outcome"] == "cancelled"
    [(saved,)] = sql("SELECT content FROM messages WHERE role = 'assistant'")
    assert FIRST_PART in saved
    [(cost, ended_at)] = sql("SELECT total_cost_usd, ended_at FROM sessions")
    [(spent_today,)] = sql("SELECT total_cost_usd FROM daily_spend")
    assert cost > 0
    assert spent_today == pytest.approx(cost)
    assert ended_at is not None
    [digest] = get_hachi_paths().data_dir.rglob("journal/*.og")
    assert "a question" in digest.read_text(encoding="utf-8")


def test_a_client_that_follows_the_session_gets_the_whole_answer(held: World) -> None:
    """The events of the running turn stayed with the old agent, which nobody read."""
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        session_id = gateway.open_session()
        turn = _ask(clients, gateway, session_id)
        before = gateway.events(session_id)
        _save_a_setting(gateway)
        during = gateway.events(session_id, after=before[-1]["sequence"])
        cursor = [*before, *during][-1]["sequence"]
        _finish_answers(held)
        turn.result(timeout=10).raise_for_status()

        after = gateway.events(session_id, after=cursor)
        everything = gateway.events(session_id)
        gateway.say(session_id, "another question")
        next_turn = gateway.events(session_id, after=everything[-1]["sequence"])
    pieces = [e["payload"]["text"] for e in after if e["event_type"] == "text.stream.delta"]
    assert pieces == ["RESULT a question"]
    assert _names(after).count("session.chat.completed") == 1
    assert everything == [*before, *during, *after]
    assert "session.shutdown" not in _names(everything)
    assert _names(next_turn).count("session.chat.completed") == 1


def test_the_session_reports_what_the_turn_costs(held: World) -> None:
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        session_id = gateway.open_session()
        turn = _ask(clients, gateway, session_id)
        _save_a_setting(gateway)
        _finish_answers(held)
        turn.result(timeout=10).raise_for_status()

        state = gateway.http.get(f"/sessions/{session_id}").json()
        spend = gateway.http.get("/spend", params={"session_id": session_id}).json()
        gateway.say(session_id, "another question")
        later = gateway.http.get("/spend", params={"session_id": session_id}).json()
    assert state["estimated_cost_usd"] == pytest.approx(COST_OF_A_TURN)
    assert spend["session"]["cost_usd"] == pytest.approx(COST_OF_A_TURN)
    assert [turn["out"] for turn in spend["turns"]] == [2_000]
    assert later["session"]["cost_usd"] == pytest.approx(2 * COST_OF_A_TURN)
    assert [turn["out"] for turn in later["turns"]] == [2_000, 2_000]
