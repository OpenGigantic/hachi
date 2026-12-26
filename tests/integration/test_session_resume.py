"""BB-1353: a client that uses its old session id after a restart carries on.

The gateway kept its session ids in memory only, so after a restart the id that
``POST /sessions`` had returned was unknown, although the conversation was saved.
"""

from __future__ import annotations

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from hachi.core.events import RuntimeEvent, now_iso
from hachi.core.llm import today_utc_str
from tests.integration.gateway_restarts import (
    CONNECT,
    COST_OF_A_TURN,
    TOKEN,
    World,
    first_run,
    run_gateway,
    set_tier,
    sql,
    wait_for_request,
)


def _typed_texts() -> list[str]:
    """Return what memory may recall as the user's own words."""
    rows = sql(
        "SELECT content FROM messages JOIN turn_origin ON message_id = messages.id"
        " WHERE from_user ORDER BY message_id"
    )
    return [str(content) for (content,) in rows]


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@pytest.mark.parametrize("which", ["gateway", "saved"])
def test_the_old_id_carries_on_in_the_same_conversation(world: World, which: str) -> None:
    session_id = getattr(first_run(), which)

    with run_gateway() as gateway:
        response = gateway.post(session_id, "second")

    assert response.status_code == 200, response.text
    assert response.json()["session_id"] == session_id
    assert world.model.user_texts() == ["first", "second"]
    assert world.model.reply_texts() == ["RESULT first"]


def test_the_conversation_stays_one_saved_session_with_its_owner(world: World) -> None:
    ids = first_run()

    for prompt in ("second", "third"):
        with run_gateway() as gateway:
            gateway.say(ids.gateway, prompt)

    assert sql("SELECT id, owner_token_hash FROM sessions") == [(ids.saved, _digest(TOKEN))]
    assert sql("SELECT content FROM messages WHERE role = 'user' ORDER BY id") == [
        ("first",),
        ("second",),
        ("third",),
    ]


def test_both_ids_reach_the_one_agent_of_a_session(world: World) -> None:
    """The web UI opens a saved conversation by its saved id while a client may have it open."""
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.say(session_id, "first")
        saved_id = str(gateway.runtime._agents[session_id]._session_id)

        gateway.say(saved_id, "second")

        assert gateway.runtime.boots == [session_id]
        assert gateway.http.get(f"/sessions/{saved_id}").json()["boot_ready"] is True
    assert world.model.user_texts() == ["first", "second"]


@pytest.mark.parametrize(
    ("surface", "recalled"),
    [("web", ["first", "second"]), ("api", []), ("telegram", [])],
)
def test_a_resumed_session_keeps_its_surface(
    world: World, surface: str, recalled: list[str]
) -> None:
    """Only what a person typed is recalled later as the user's own words."""
    with run_gateway() as gateway:
        response = gateway.http.post("/sessions", json={**CONNECT, "surface": surface})
        session_id = str(response.json()["session_id"])
        gateway.say(session_id, "first")
    with run_gateway() as gateway:
        gateway.say(session_id, "second")
        assert gateway.runtime._agents[session_id].surface == surface
    assert _typed_texts() == recalled


def test_a_resumed_session_with_an_unknown_surface_counts_as_an_app(world: World) -> None:
    ids = first_run()
    sql("UPDATE sessions SET surface = NULL")
    with run_gateway() as gateway:
        gateway.say(ids.gateway, "from who knows where")
        assert gateway.runtime._agents[ids.gateway].surface == "api"
    assert _typed_texts() == ["first"]


def test_requests_that_arrive_together_share_one_agent(world: World) -> None:
    ids = first_run()
    prompts = [f"at once {number}" for number in range(6)]
    with run_gateway() as gateway, ThreadPoolExecutor(max_workers=6) as clients:
        gateway.runtime.hold_boot = threading.Event()
        targets = [ids.gateway, ids.saved] * 3
        turns = [
            clients.submit(gateway.post, target, prompt)
            for target, prompt in zip(targets, prompts, strict=True)
        ]
        assert gateway.runtime.boot_started.wait(timeout=20)
        threading.Event().wait(0.3)  # Let the other requests reach the resume.
        gateway.runtime.hold_boot.set()

        assert [turn.result(timeout=30).status_code for turn in turns] == [200] * 6
        assert gateway.runtime.boots == [ids.gateway]

    assert sorted(world.model.user_texts()) == sorted(["first", *prompts])
    assert len(sql("SELECT id FROM sessions")) == 1


def test_a_run_that_waited_wakes_in_the_agent_of_its_session(world: World) -> None:
    """A waiting run names the saved id, and it started a second agent for it."""
    ids = first_run()
    with run_gateway() as gateway:
        gateway.say(ids.gateway, "second")
        agent = gateway.runtime.rehydrate_session(ids.saved)

        assert agent is gateway.runtime._agents[ids.gateway]
        assert gateway.runtime.boots == [ids.gateway]


def test_a_run_that_wakes_first_shares_its_agent_with_the_next_request(world: World) -> None:
    ids = first_run()
    with run_gateway() as gateway:
        agent = gateway.runtime.rehydrate_session(ids.saved)
        assert agent is not None
        gateway.say(ids.gateway, "second")

        assert gateway.runtime.boots == [ids.gateway]
        assert gateway.runtime._agents == {ids.gateway: agent}


def test_costs_and_the_title_carry_on_in_the_same_row(world: World) -> None:
    ids = first_run()
    sql("UPDATE sessions SET title = 'My title'")
    query = "SELECT total_tokens, total_cost_usd, title FROM sessions WHERE id = ?"
    [(tokens, cost, title)] = sql(query, ids.saved)
    assert (tokens, cost) == (2_000, pytest.approx(COST_OF_A_TURN))

    with run_gateway() as gateway:
        gateway.say(ids.gateway, "second")
        state = gateway.http.get(f"/sessions/{ids.gateway}").json()

    assert (state["total_tokens"], state["estimated_cost_usd"]) == (4_000, 2 * COST_OF_A_TURN)
    assert sql(query, ids.saved) == [(4_000, pytest.approx(2 * COST_OF_A_TURN), title)]
    [(today,)] = sql("SELECT total_cost_usd FROM daily_spend WHERE date = ?", today_utc_str())
    assert today == pytest.approx(2 * COST_OF_A_TURN)


def test_a_restart_does_not_reset_the_session_cap(world: World) -> None:
    world.set_limits("max_session_tokens = 2000")
    ids = first_run()
    asked = len(world.model.requests)

    with run_gateway() as gateway:
        reply = gateway.say(ids.gateway, "second")

    assert "BUDGET LIMIT REACHED" in reply
    assert len(world.model.requests) == asked


def test_a_restart_counts_the_daily_cap_once(world: World) -> None:
    """The ledger holds the old cost already, so it must not count a second time.

    The cap refuses a call that could cross it, and the next call could cost $0.107.
    """
    ids = first_run("one", "two", "three")  # $0.0375
    world.set_limits("max_daily_cost_usd = 0.16")

    with run_gateway() as gateway:
        assert "BUDGET LIMIT REACHED" not in gateway.say(ids.gateway, "four")

    world.set_limits("max_daily_cost_usd = 0.15")
    with run_gateway() as gateway:
        assert "BUDGET LIMIT REACHED" in gateway.say(ids.gateway, "five")


def _texts(events: list[dict[str, Any]]) -> list[str]:
    return [e["payload"]["text"] for e in events if e["event_type"] == "text.stream.delta"]


def test_an_old_cursor_gets_the_new_events_and_only_those(world: World) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        for number in range(4):  # More events than the later runs have.
            gateway.say(session_id, f"first {number}")
        cursor = gateway.events(session_id)[-1]["sequence"]

    for prompt in ("second", "third"):
        with run_gateway() as gateway:
            assert gateway.events(session_id, after=cursor) == []
            gateway.say(session_id, prompt)
            new = gateway.events(session_id, after=cursor)
            assert _texts(new) == [f"RESULT {prompt}"]
            sequences = [event["sequence"] for event in new]
            assert sequences == sorted(set(sequences))
            assert sequences[0] > cursor
            cursor = sequences[-1]


@pytest.mark.parametrize("which", ["gateway", "saved"])
def test_a_client_that_starts_from_zero_gets_the_earlier_conversation_too(
    world: World, which: str
) -> None:
    session_id = getattr(first_run(), which)
    with run_gateway() as gateway:
        assert _texts(gateway.events(session_id)) == ["RESULT first"]
        gateway.say(session_id, "second")
        assert _texts(gateway.events(session_id)) == ["RESULT first", "RESULT second"]


def test_a_stream_opened_before_the_resume_shows_the_turn_live(
    world: World, tmp_path: Path
) -> None:
    """The web UI opens the stream first, then sends the message that resumes the session."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    set_tier("guided", allowed)
    ids = first_run()
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        cursor = gateway.events(ids.saved)[-1]["sequence"]
        params = {"after": cursor, "poll_interval": 0.05, "max_idle_cycles": 600}
        with gateway.http.stream("GET", f"/sessions/{ids.saved}/stream", params=params) as stream:
            lines = stream.iter_lines()
            assert next(lines) == ": connected"
            turn = clients.submit(gateway.call_tool, ids.saved, "read_file", path="/etc/hosts")
            asked = next(line for line in lines if line.startswith("event: permission.requested"))
            assert asked
            assert not turn.done()
            request = wait_for_request(gateway)
            gateway.http.post(f"/approvals/{request}", json={"action": "deny"})
            assert "Permission Denied" in turn.result(timeout=20)


def test_a_cursor_from_before_events_were_numbered_by_run_still_works(world: World) -> None:
    """The old numbers counted live events, which are more than the saved history has."""
    ids = first_run()
    with run_gateway() as gateway:
        gateway.say(ids.gateway, "second")
        assert _texts(gateway.events(ids.gateway, after=57)) == ["RESULT second"]


def test_a_saved_id_shows_the_whole_conversation_when_the_live_log_is_cut(world: World) -> None:
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.say(session_id, "first")
        agent = gateway.runtime._agents[session_id]
        for _number in range(2_100):  # The log keeps the last 2,000 events.
            agent._read_models.append_event(RuntimeEvent("test.noise", {}, now_iso()))
        gateway.say(session_id, "second")

        for either_id in (session_id, str(agent._session_id)):
            assert _texts(gateway.events(either_id)) == ["RESULT first", "RESULT second"]


def test_a_turn_can_be_stopped_by_the_saved_id(world: World, tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    set_tier("guided", allowed)
    ids = first_run()
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        turn = clients.submit(gateway.call_tool, ids.saved, "read_file", path="/etc/x")
        wait_for_request(gateway)
        stopped = gateway.http.post(f"/sessions/{ids.saved}/interrupt")
        assert stopped.json()["interrupted"] is True
        turn.result(timeout=20)


def test_a_session_from_before_the_link_resumes_by_its_saved_id(world: World) -> None:
    ids = first_run()
    sql("UPDATE sessions SET gateway_session_id = NULL, runs = 0")

    for prompt in ("second", "third"):
        with run_gateway() as gateway:
            assert gateway.post(ids.gateway, prompt).json()["code"] == "unknown_session"
            gateway.say(ids.saved, prompt)

    assert world.model.user_texts() == ["first", "second", "third"]
    assert sql("SELECT id FROM sessions") == [(ids.saved,)]


def test_only_a_message_starts_an_agent(world: World) -> None:
    all_ids = [first_run() for _number in range(3)]
    with run_gateway() as gateway:
        assert gateway.runtime.boots == []
        gateway.http.get("/sessions").raise_for_status()
        for ids in all_ids:
            for session_id in ids:
                gateway.http.get(f"/sessions/{session_id}").raise_for_status()
                gateway.http.get(f"/sessions/{session_id}/messages").raise_for_status()
                gateway.http.post(f"/sessions/{session_id}/interrupt").raise_for_status()
                assert _texts(gateway.events(session_id)) == ["RESULT first"]
        assert gateway.runtime.boots == []

        gateway.say(all_ids[1].gateway, "second")
        assert gateway.runtime.boots == [all_ids[1].gateway]


def test_resumed_sessions_count_toward_the_session_limit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = first_run(), first_run()
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    world.model.hold = threading.Event()
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        busy = clients.submit(gateway.say, first.gateway, "second")
        assert gateway.runtime.boot_started.wait(timeout=20)
        refused = gateway.post(second.gateway, "second")
        world.model.hold.set()
        assert busy.result(timeout=30) == "RESULT second"
        assert gateway.runtime.boots == [first.gateway]
    assert refused.status_code == 400
    assert "Maximum active sessions" in refused.json()["message"]


def test_an_agent_that_fails_to_start_can_be_tried_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = first_run()
    with run_gateway() as gateway:
        with monkeypatch.context() as patch:
            patch.setattr(
                "hachi.cli.gateway_runtime._base.boot_agent",
                lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("no model")),
            )
            assert gateway.post(ids.gateway, "second").status_code == 503
        gateway.say(ids.gateway, "third")
    assert world.model.user_texts() == ["first", "third"]


def test_a_retried_message_gets_its_first_answer_without_starting_an_agent(world: World) -> None:
    headers = {"Idempotency-Key": "same-key"}
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        path = f"/sessions/{session_id}/messages"
        first = gateway.http.post(path, json={"prompt": "first"}, headers=headers)
    with run_gateway() as gateway:
        again = gateway.http.post(path, json={"prompt": "first"}, headers=headers)
        assert gateway.runtime.boots == []
    assert again.json() == first.json()
