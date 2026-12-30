"""BB-1441: a provider change keeps the conversation of every live session.

The change starts a new agent for each live session, because an agent's model client is
fixed when it starts. The new agent used to start with an empty conversation of its own.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import (
    CONNECT,
    COST_OF_A_TURN,
    Gateway,
    World,
    run_gateway,
    set_tier,
    sql,
    wait_for_request,
)


def _change_provider(gateway: Gateway, world: World, model: str = "gpt-4o-mini") -> None:
    provider = {"kind": "openai-compatible", "model": model, "base_url": world.base_url}
    gateway.http.put("/config/provider", json={"provider": provider}).raise_for_status()


def _change_the_tier(gateway: Gateway, _world: World) -> None:
    tier = {"permissions": {"tier": "guided"}}
    gateway.http.put("/config/permissions", json=tier).raise_for_status()


def test_a_live_session_keeps_its_history_and_its_row(world: World) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.say(session_id, "first")
        before = sql("SELECT id, owner_token_hash FROM sessions")

        _change_provider(gateway, world)
        gateway.say(session_id, "second")

        assert gateway.runtime.boots == [session_id, session_id]
        assert gateway.runtime._agents[session_id].model_name == "gpt-4o-mini"
    assert world.model.user_texts() == ["first", "second"]
    assert world.model.reply_texts() == ["RESULT first"]
    assert sql("SELECT id, owner_token_hash FROM sessions") == before
    assert sql("SELECT count(*) FROM messages") == [(4,)]


def test_a_new_permission_tier_keeps_the_conversation_in_its_row(world: World) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.say(session_id, "first")
        tier = {"permissions": {"tier": "guided"}}
        gateway.http.put("/config/permissions", json=tier).raise_for_status()
        gateway.say(session_id, "second")
        assert gateway.runtime.boots == [session_id, session_id]
    assert world.model.user_texts() == ["first", "second"]
    assert world.model.reply_texts() == ["RESULT first"]
    assert sql("SELECT count(*) FROM sessions") == [(1,)]


@pytest.mark.parametrize("changes", [1, 2])
def test_a_turn_that_runs_during_the_change_is_part_of_the_history(
    world: World, tmp_path: Path, changes: int
) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    set_tier("guided", allowed)
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        session_id = gateway.open_session()
        gateway.say(session_id, "first")
        turn = clients.submit(gateway.call_tool, session_id, "read_file", path="/etc/x")
        request = wait_for_request(gateway)

        for _change in range(changes):
            _change_provider(gateway, world, "gpt-4o")
        gateway.http.post(f"/approvals/{request}", json={"action": "deny"}).raise_for_status()
        answer = turn.result(timeout=20)
        assert "Permission Denied" in answer
        gateway.say(session_id, "third")

        texts, replies = world.model.user_texts(), world.model.reply_texts()
        state = gateway.http.get(f"/sessions/{session_id}").json()
    assert [text.split(" ")[0] for text in texts] == ["first", "CALL", "third"]
    assert replies == ["RESULT first", answer]
    # The turn with the tool call asked the model twice.
    assert state["estimated_cost_usd"] == pytest.approx(4 * COST_OF_A_TURN)
    assert sql("SELECT total_tokens FROM sessions") == [(8_000,)]
    [(spent_today,)] = sql("SELECT total_cost_usd FROM daily_spend")
    assert spent_today == pytest.approx(4 * COST_OF_A_TURN)


def test_the_old_agent_does_not_end_the_session_it_handed_over(world: World) -> None:
    """The session list and the web UI take a session with an end for an old one."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.say(session_id, "first")
        _change_provider(gateway, world)
        assert sql("SELECT ended_at FROM sessions") == [(None,)]
    [(ended_at,)] = sql("SELECT ended_at FROM sessions")
    assert ended_at is not None
    episodes = list(get_hachi_paths().data_dir.rglob("journal/*.og"))
    assert len(episodes) == 1


def test_a_client_that_follows_the_events_sees_the_next_turn(world: World) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.say(session_id, "first")
        cursor = gateway.events(session_id)[-1]["sequence"]

        _change_provider(gateway, world)
        gateway.say(session_id, "second")

        new = gateway.events(session_id, after=cursor)
    texts = [e["payload"]["text"] for e in new if e["event_type"] == "text.stream.delta"]
    assert texts == ["RESULT second"]


def test_the_surface_of_a_session_outlives_the_change(world: World) -> None:
    with run_gateway() as gateway:
        response = gateway.http.post("/sessions", json={**CONNECT, "surface": "api"})
        session_id = str(response.json()["session_id"])
        gateway.say(session_id, "first")
        _change_provider(gateway, world)
        gateway.say(session_id, "second")
    assert sql("SELECT max(from_user) FROM turn_origin") == [(0,)]


def test_a_channel_sender_and_an_app_keep_their_conversations(world: World) -> None:
    with run_gateway() as gateway:
        message = {"sender_id": "someone", "text": "from the form"}
        gateway.http.post("/channels/web-form/inbound", json=message).raise_for_status()
        _change_provider(gateway, world)
        message["text"] = "me again"
        gateway.http.post("/channels/web-form/inbound", json=message).raise_for_status()
    texts = world.model.user_texts()
    assert len(texts) == 2
    assert "from the form" in texts[0]
    assert "me again" in texts[1]


@pytest.mark.parametrize("change", [_change_provider, _change_the_tier])
def test_an_edited_message_is_gone_also_after_a_change(
    world: World, change: Callable[[Gateway, World], None]
) -> None:
    """BB-1060."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.say(session_id, "first")
        turn = gateway.post(session_id, "It is called Lantern.").json()["turn_id"]
        change(gateway, world)
        message = {"prompt": "It is called Beacon.", "rewind_to_turn_id": turn}
        gateway.http.post(f"/sessions/{session_id}/messages", json=message).raise_for_status()
    assert world.model.user_texts() == ["first", "It is called Beacon."]
    assert world.model.reply_texts() == ["RESULT first"]
    assert sql("SELECT count(*) FROM messages") == [(4,)]
