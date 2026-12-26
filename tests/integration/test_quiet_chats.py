"""A gateway that runs for weeks opens every new chat, because quiet ones rest (BB-702)."""

from __future__ import annotations

import gc
import hashlib
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession
from tests.integration.gateway_restarts import (
    CONNECT,
    COST_OF_A_TURN,
    TOKEN,
    Gateway,
    World,
    run_gateway,
    set_tier,
    sql,
    wait_for_request,
)

_PLACES = 3


@pytest.fixture
def few_places(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the gateway have only a few chats open."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", str(_PLACES))


def _wait_for_requests(world: World, count: int) -> None:
    """Wait until the model has got that many messages in all."""
    for _attempt in range(1_000):
        if len(world.model.requests) >= count:
            return
        threading.Event().wait(0.02)
    raise AssertionError("the model got no message")


@pytest.mark.usefixtures("few_places")
def test_a_full_gateway_opens_a_new_chat_and_carries_on_the_old_ones(world: World) -> None:
    with run_gateway() as gateway:
        chats = gateway.open_chats(2 * _PLACES)

        for number, chat in enumerate(chats):
            gateway.say(chat, "again")
            assert world.model.user_texts() == [f"message {number}", "again"]

        assert gateway.http.get("/readiness").json()["active_connections"] == _PLACES


@pytest.mark.usefixtures("world", "few_places")
def test_the_chat_that_was_quiet_the_longest_rests() -> None:
    with run_gateway() as gateway:
        first, second, third = gateway.open_chats(_PLACES)
        gateway.say(first, "again")
        fourth = gateway.open_session()

        assert set(gateway.runtime._agents) == {first, third, fourth}
        assert gateway.http.get(f"/sessions/{second}").json()["status"] == "expired"


@pytest.mark.usefixtures("few_places")
def test_a_chat_that_answers_does_not_rest(world: World) -> None:
    with run_gateway() as gateway, ThreadPoolExecutor() as pool:
        chats = [gateway.open_session() for _ in range(_PLACES)]
        for chat in chats:
            gateway.say(chat, "hello")
        world.model.hold = threading.Event()
        asked = len(world.model.requests) + len(chats)
        try:
            answers = [pool.submit(gateway.say, chat, "a long one") for chat in chats]
            _wait_for_requests(world, asked)
            refused = gateway.http.post("/sessions", json=CONNECT)
        finally:
            world.model.hold.set()

        assert [answer.result(timeout=30) for answer in answers] == ["RESULT a long one"] * _PLACES
    assert refused.status_code == 400
    assert "Maximum active sessions" in refused.json()["message"]


@pytest.mark.usefixtures("world", "few_places")
def test_a_client_that_follows_a_resting_chat_misses_nothing() -> None:
    """It keeps its place in the events, whoever sends the next message."""
    with run_gateway() as gateway:
        chat = gateway.open_chats(1)[0]
        seen = gateway.events(chat)[-1]["sequence"]
        gateway.open_chats(_PLACES)
        assert chat not in gateway.runtime._agents
        assert gateway.events(chat, after=seen) == []

        gateway.say(chat, "again")

        news = gateway.events(chat, after=seen)
    started = [
        e["payload"]["user_input"] for e in news if e["event_type"] == "session.chat.started"
    ]
    assert started == ["again"]


@pytest.mark.usefixtures("few_places")
@pytest.mark.parametrize("rests", [False, True])
def test_the_cleanup_of_empty_chats_spares_an_open_one(world: World, *, rests: bool) -> None:
    """BB-735: none of its later answers could be saved."""
    with run_gateway() as gateway:
        chat = gateway.open_session()
        if rests:
            gateway.open_chats(_PLACES)
            assert chat not in gateway.runtime._agents
        gateway.http.delete(f"/sessions/{gateway.open_session()}").raise_for_status()

        assert gateway.http.post("/sessions/cleanup-empty").json() == {"removed": 1}

        assert gateway.say(chat, "hello") == "RESULT hello"
        assert ("hello",) in sql("SELECT content FROM messages WHERE role = 'user'")
    assert world.model.user_texts() == ["hello"]


def test_the_cleanup_of_empty_chats_removes_what_a_killed_gateway_left(world: World) -> None:
    with run_gateway() as gateway:
        gateway.open_session()
    # A gateway that is killed leaves its empty chats open.
    sql("UPDATE sessions SET started_at = '2026-01-01T00:00:00+00:00', closed_at = NULL")
    with run_gateway() as gateway:
        assert gateway.http.post("/sessions/cleanup-empty").json() == {"removed": 1}
    assert sql("SELECT * FROM sessions") == []


@pytest.mark.usefixtures("few_places")
def test_a_chat_without_a_message_yet_can_rest_too(world: World) -> None:
    with run_gateway() as gateway:
        unused = gateway.open_session()
        gateway.open_chats(_PLACES)
        assert unused not in gateway.runtime._agents

        gateway.say(unused, "hello")

    assert world.model.user_texts() == ["hello"]


@pytest.mark.usefixtures("few_places")
def test_a_sender_in_a_channel_keeps_the_conversation(world: World) -> None:
    with run_gateway() as gateway:
        gateway.plane.complete_chat("my name is Ada", session_key="telegram:1")
        gateway.open_chats(_PLACES)

        gateway.plane.complete_chat("what is my name?", session_key="telegram:1")

    assert world.model.user_texts() == ["my name is Ada", "what is my name?"]


@pytest.mark.usefixtures("few_places")
def test_a_chat_can_go_to_rest_right_before_a_message_from_a_channel(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message found the chat open, and then failed (BB-708)."""
    with run_gateway() as gateway:
        gateway.plane.complete_chat("my name is Ada", session_key="telegram:1")
        find = gateway.plane.get_or_create_session

        def find_and_be_late(session_key: str, *, owner_token_hash: str | None = None) -> str:
            found = find(session_key, owner_token_hash=owner_token_hash)
            gateway.open_chats(_PLACES)
            return found

        monkeypatch.setattr(gateway.plane, "get_or_create_session", find_and_be_late)

        gateway.plane.complete_chat("what is my name?", session_key="telegram:1")

    assert world.model.user_texts() == ["my name is Ada", "what is my name?"]


@pytest.mark.usefixtures("world", "few_places")
def test_a_resting_chat_still_belongs_to_its_owner() -> None:
    with run_gateway() as gateway:
        chat = gateway.open_chats(_PLACES + 1)[0]

        stranger = gateway.http.post(
            f"/sessions/{chat}/messages",
            json={"prompt": "tell me"},
            headers={"Authorization": f"Bearer {TOKEN}x"},
        )

    assert stranger.status_code in {401, 403, 404}


@pytest.mark.usefixtures("world", "few_places")
def test_a_chat_that_opens_gets_the_place_of_the_one_that_rests_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While that one ended, others took its place, and all the next ones (BB-714)."""
    ends, may_end = threading.Event(), threading.Event()
    shutdown = AgentSession.shutdown

    def shut_down_slowly(agent: AgentSession, **options: Any) -> None:
        if not ends.is_set():
            ends.set()
            may_end.wait(30)
        shutdown(agent, **options)

    with run_gateway() as gateway, ThreadPoolExecutor(1) as other_client:
        gateway.open_chats(_PLACES)
        monkeypatch.setattr(AgentSession, "shutdown", shut_down_slowly)
        slow = other_client.submit(gateway.open_session)
        assert ends.wait(10)
        try:
            gateway.open_chats(_PLACES)
        finally:
            may_end.set()

        assert gateway.say(slow.result(timeout=30), "hello") == "RESULT hello"


@pytest.mark.usefixtures("few_places")
def test_a_resting_chat_reports_what_it_has_cost(world: World) -> None:
    """The report was the one of the chat that was opened last (BB-712)."""
    with run_gateway() as gateway:
        [chat] = gateway.open_chats(1)
        world.model.tokens *= 10
        gateway.open_chats(_PLACES)
        assert chat not in gateway.runtime._agents

        spend = gateway.http.get("/spend", params={"session_id": chat}).json()
        state = gateway.http.get(f"/sessions/{chat}").json()

    assert spend["session"] == {"session_id": chat, "cost_usd": COST_OF_A_TURN, "turns": 1}
    [model] = spend["models"]
    assert (model["name"], model["tokens"], model["cost_usd"]) == ("gpt-4o", 2_000, COST_OF_A_TURN)
    assert (state["total_tokens"], state["estimated_cost_usd"]) == (2_000, COST_OF_A_TURN)


@pytest.mark.usefixtures("world", "few_places")
def test_a_chat_that_waits_for_approval_does_not_rest() -> None:
    set_tier("guided")
    with run_gateway() as gateway, ThreadPoolExecutor() as pool:
        chat = gateway.open_session()
        asking = pool.submit(gateway.call_tool, chat, "read_file", path="/etc/hosts")
        request = wait_for_request(gateway)
        gateway.open_chats(_PLACES + 1)

        gateway.http.post(f"/approvals/{request}", json={"action": "deny"}).raise_for_status()

        assert "RESULT" in asking.result(timeout=30)


@pytest.mark.usefixtures("world")
def test_most_quiet_chats_rest_long_before_the_gateway_is_full() -> None:
    """Each one that is awake has a thread and five files, and macOS allows 256 files."""
    with run_gateway() as gateway:
        chats = gateway.open_chats(25)

        assert set(gateway.runtime._agents) == set(chats[-20:])


@pytest.mark.usefixtures("world")
def test_the_gateway_stays_ready_when_its_newest_chat_is_closed() -> None:
    """Its worker thread ended with it, and the health check took that for a crash (BB-703)."""
    with run_gateway() as gateway:
        _older, newest = gateway.open_chats(2)
        gateway.http.delete(f"/sessions/{newest}").raise_for_status()

        readiness = gateway.http.get("/readiness").json()

    assert "job_worker" not in readiness["blockers"]


@pytest.mark.usefixtures("world")
@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no list of open files")
def test_a_closed_chat_leaves_no_file_open() -> None:
    """The files of its job queue stayed open until the garbage collector ran (BB-704).

    SQLite keeps a file for its next connection while another one has the database open, so
    their number grows to that of the chats that were open at once, and then stays.
    """
    gc.disable()
    try:
        with run_gateway() as gateway:
            _open_and_close(gateway, 10)
            before = len(os.listdir("/dev/fd"))
            _open_and_close(gateway, 10)
            assert len(os.listdir("/dev/fd")) <= before
    finally:
        gc.enable()


@pytest.mark.usefixtures("world")
def test_the_agents_of_closed_chats_do_not_pile_up_in_memory() -> None:
    """The garbage collector doesn't see most of what they hold, so it rarely ran (BB-702)."""
    gc.collect()
    gc.disable()
    try:
        with run_gateway() as gateway:
            _open_and_close(gateway, 25)
            agents = sum(isinstance(found, AgentSession) for found in gc.get_objects())
    finally:
        gc.enable()
    assert agents < 11


def _open_and_close(gateway: Gateway, count: int) -> None:
    for chat in gateway.open_chats(count):
        gateway.http.delete(f"/sessions/{chat}").raise_for_status()


@pytest.mark.usefixtures("world", "few_places")
def test_a_chat_that_rests_unused_is_not_unknown() -> None:
    with run_gateway() as gateway:
        chat = gateway.open_session()
        [(saved_id,)] = sql("SELECT id FROM sessions")
        gateway.open_chats(_PLACES)
        assert chat not in gateway.runtime._agents

        state = gateway.http.get(f"/sessions/{chat}")

    assert state.status_code == 200, state.text
    assert (state.json()["session_id"], state.json()["total_tokens"]) == (saved_id, 0)


def test_a_request_goes_on_when_a_chat_ends_that_it_has_nothing_to_do_with(
    monkeypatch: pytest.MonkeyPatch, world: World
) -> None:
    """BB-723: the list of chats was read through the connection of a chat, which closed."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    read = SessionStore.get_recent_sessions
    with run_gateway() as gateway:
        first = gateway.open_session()
        gateway.say(first, "hello")

        def _read_late(store: SessionStore, limit: int = 10) -> list[dict[str, Any]]:
            gateway.runtime.close_connection(first)
            return read(store, limit)

        monkeypatch.setattr(SessionStore, "get_recent_sessions", _read_late)
        listed = gateway.http.get("/sessions")

    assert listed.status_code == 200, listed.text
    assert len(world.model.requests) == 1


@pytest.mark.usefixtures("world")
def test_a_chat_that_rests_before_its_owner_is_saved_belongs_to_its_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-724: another client opened a chat in between, and then nobody could use the first."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    with run_gateway() as gateway:
        save_owner = gateway.plane.set_session_owner

        def _save_late(session_id: str, owner_token_hash: str) -> None:
            monkeypatch.setattr(gateway.plane, "set_session_owner", save_owner)
            gateway.open_session()
            save_owner(session_id, owner_token_hash)

        monkeypatch.setattr(gateway.plane, "set_session_owner", _save_late)
        chat = gateway.open_session()

        assert "hello" in gateway.say(chat, "hello")
    owners = sql("SELECT owner_token_hash FROM sessions WHERE gateway_session_id = ?", chat)
    assert owners == [(hashlib.sha256(TOKEN.encode()).hexdigest(),)]
