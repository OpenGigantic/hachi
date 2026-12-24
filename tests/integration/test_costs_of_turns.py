"""`GET /spend` shows each turn with what it cost itself (BB-678)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from tests.integration.gateway_restarts import (
    COST_OF_A_TURN,
    Gateway,
    World,
    first_run,
    run_gateway,
)


def _turns(gateway: Gateway, session_id: str) -> list[dict[str, Any]]:
    spend = gateway.http.get("/spend", params={"session_id": session_id}).json()
    return list(spend["turns"])


def _stop_a_turn(world: World, gateway: Gateway, session_id: str) -> None:
    """Stop an answer after its first words."""
    world.model.preamble = ("The first words.",)
    world.model.hold = threading.Event()
    with ThreadPoolExecutor() as clients:
        turn = clients.submit(gateway.post, session_id, "a question")
        for _attempt in range(1_000):
            events = [event["event_type"] for event in gateway.events(session_id)]
            if "text.stream.delta" in events:
                break
            threading.Event().wait(0.02)
        gateway.http.post(f"/sessions/{session_id}/interrupt").raise_for_status()
        assert turn.result(timeout=10).json()["outcome"] == "cancelled"
    world.model.hold.set()
    world.model.preamble = ()
    world.model.hold = None


def test_a_stopped_turn_has_a_row_of_its_own(world: World) -> None:
    """BB-678: its cost was in the row of the next turn."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        _stop_a_turn(world, gateway, session_id)
        [stopped] = _turns(gateway, session_id)
        gateway.say(session_id, "another question")
        rows = _turns(gateway, session_id)

    assert stopped["cost"] > 0
    assert rows[0] == stopped
    assert [(row["out"], row["cost"]) for row in rows[1:]] == [(2_000, pytest.approx(0.0125))]


@pytest.mark.usefixtures("world")
def test_the_first_turn_after_a_restart_has_only_its_own_cost() -> None:
    """BB-678: its row had the cost of the whole conversation."""
    conversation = first_run("one", "two")

    with run_gateway() as gateway:
        gateway.say(conversation.gateway, "three")
        rows = _turns(gateway, conversation.gateway)

    assert [(row["out"], row["cost"]) for row in rows] == [(2_000, COST_OF_A_TURN)]


@pytest.mark.usefixtures("world")
def test_the_calls_of_one_turn_are_one_row() -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.call_tool(session_id, "list_skills")
        rows = _turns(gateway, session_id)

    assert [row["out"] for row in rows] == [4_000]
