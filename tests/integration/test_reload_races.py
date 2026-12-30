"""A setting that is saved while chats rest, come back, or end, or another one is saved.

Each open chat gets a new agent then, which takes a moment. It takes the time of its tool
servers too, so the chats can change in the meantime.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.config import get_hachi_paths
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.jobs.scheduler import Schedule, Scheduler, ScheduleStore
from tests.integration.gateway_restarts import Gateway, World, first_run, run_gateway, sql
from tests.integration.mcp_server import running_mcp_server
from tests.integration.test_woken_tasks import serve, suspend, wait_for, wait_for_status

_PLACES = 3
_WAIT_SECONDS = 20.0


@pytest.fixture(autouse=True)
def few_places(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the gateway have only a few chats open."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", str(_PLACES))


class SlowStarts:
    """Makes the agents of chosen chats wait before they start."""

    def __init__(self, gateway: Gateway, chats: list[str], patch: pytest.MonkeyPatch) -> None:
        self.started = {chat: threading.Event() for chat in chats}
        self.may_start = {chat: threading.Event() for chat in chats}
        self._boot: Callable[..., AgentSession] = gateway.runtime._boot_session_agent
        patch.setattr(gateway.runtime, "_boot_session_agent", self._start)

    def _start(self, session_id: str, resume_session_id: str | None = None) -> AgentSession:
        if session_id in self.started:
            self.started[session_id].set()
            assert self.may_start[session_id].wait(_WAIT_SECONDS)
        return self._boot(session_id, resume_session_id)


def test_a_chat_that_comes_back_while_a_setting_is_saved_keeps_its_conversation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The setting's new agent took the chat's id for an empty conversation (BB-709)."""
    with run_gateway() as gateway, ThreadPoolExecutor() as pool:
        first, second, _third = gateway.open_chats(_PLACES)
        gateway.say(first, "again")
        slow = SlowStarts(gateway, [first, second], monkeypatch)
        saving = pool.submit(gateway.runtime.update_permissions, {"tier": "guided"})
        assert slow.started[first].wait(_WAIT_SECONDS)
        gateway.open_session()
        assert second not in gateway.runtime._agents

        answer = pool.submit(gateway.say, second, "hello again")
        assert slow.started[second].wait(_WAIT_SECONDS)
        slow.may_start[first].set()
        threading.Event().wait(0.5)  # The setting gets to the second chat.
        slow.may_start[second].set()
        answer.result(_WAIT_SECONDS)
        saving.result(_WAIT_SECONDS)
        gateway.open_chats(_PLACES)
        gateway.say(second, "and now?")

    assert world.model.user_texts() == ["message 1", "hello again", "and now?"]


@pytest.mark.usefixtures("world")
def test_a_chat_that_is_deleted_while_a_setting_is_saved_stays_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with run_gateway(token=None) as gateway, ThreadPoolExecutor() as pool:
        [chat] = gateway.open_chats(1)
        [(saved_id,)] = sql("SELECT id FROM sessions")
        slow = SlowStarts(gateway, [chat], monkeypatch)
        saving = pool.submit(gateway.runtime.update_permissions, {"tier": "guided"})
        assert slow.started[chat].wait(_WAIT_SECONDS)
        gateway.http.delete(f"/sessions/{saved_id}").raise_for_status()
        slow.may_start[chat].set()
        saving.result(_WAIT_SECONDS)

        answer = gateway.post(chat, "are you there?")

    assert answer.json()["code"] == "unknown_session"


@pytest.mark.usefixtures("world")
def test_of_two_settings_that_are_saved_at_once_a_chat_gets_both(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The new agent of the later one was thrown away, so the chat kept the old value."""
    with run_gateway() as gateway, ThreadPoolExecutor() as pool:
        [chat] = gateway.open_chats(1)
        boot = gateway.runtime._boot_session_agent
        ready = [threading.Event(), threading.Event()]
        may_go_on = [threading.Event(), threading.Event()]
        numbers = iter(range(2))

        def boot_and_wait(session_id: str, resume_session_id: str | None = None) -> AgentSession:
            agent = boot(session_id, resume_session_id)
            number = next(numbers)
            ready[number].set()
            assert may_go_on[number].wait(_WAIT_SECONDS)
            return agent

        monkeypatch.setattr(gateway.runtime, "_boot_session_agent", boot_and_wait)
        earlier = pool.submit(gateway.runtime.update_permissions, {"tier": "guided"})
        assert ready[0].wait(_WAIT_SECONDS)
        later = pool.submit(gateway.runtime.update_provider, {"model": "gpt-4o-mini"})
        ready[1].wait(1)  # It starts at once, unless it waits for the earlier one.
        may_go_on[0].set()
        earlier.result(_WAIT_SECONDS)
        may_go_on[1].set()
        later.result(_WAIT_SECONDS)

        assert gateway.http.get(f"/sessions/{chat}").json()["model_name"] == "gpt-4o-mini"


@pytest.mark.parametrize("way", ["new chat", "resting chat", "waiting task"])
def test_a_chat_that_opens_while_the_tier_is_saved_has_the_new_one(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, way: str
) -> None:
    """Its agent had read the old tier by then, and kept it (BB-719)."""
    note = tmp_path / "note.txt"
    call = {"name": "write_file", "input": {"path": str(note), "content": "hello"}}
    message = f"CALL {json.dumps(call)}"
    with serve(world) as gateway, ThreadPoolExecutor() as pool:
        gateway.runtime.update_permissions({"tier": "unrestricted"})
        resting = gateway.open_session()
        run = suspend(gateway, resting)
        gateway.open_chats(_PLACES)
        assert resting not in gateway.runtime._agents
        ways: dict[str, Callable[[], object]] = {
            "new chat": lambda: gateway.say(gateway.open_session(), message),
            "resting chat": lambda: gateway.say(resting, message),
            "waiting task": lambda: _wake_and_wait(gateway, run, message),
        }
        ready, may_go_on = _hold_next_agent(gateway, monkeypatch)

        opening = pool.submit(ways[way])
        assert ready.wait(_WAIT_SECONDS)
        gateway.runtime.update_permissions({"tier": "sandbox"})
        may_go_on.set()
        opening.result(_WAIT_SECONDS)

        assert any(message in text for text in world.model.user_texts())
        assert not note.exists()
        assert _read_ends("%write_file%") == [(None,)]


@pytest.mark.usefixtures("world")
def test_a_chat_that_came_back_while_a_setting_is_saved_does_not_count_as_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setting's agent for it was the newest one, so its end ended the chat (BB-720)."""
    with run_gateway() as gateway, ThreadPoolExecutor() as pool:
        [chat] = gateway.open_chats(1)
        ready, may_go_on = _hold_next_agent(gateway, monkeypatch, has_started=False)
        saving = pool.submit(gateway.runtime.update_permissions, {"tier": "guided"})
        assert ready.wait(_WAIT_SECONDS)
        gateway.open_chats(_PLACES)
        gateway.say(chat, "hello again")

        may_go_on.set()
        saving.result(_WAIT_SECONDS)

        assert _read_ends("hello again") == [(None,)]


def test_a_scheduled_run_that_starts_while_the_tier_is_saved_has_the_new_one(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """BB-734: nobody watches such a run, and it kept the old tier until its end."""
    note = tmp_path / "note.txt"
    call = {"name": "write_file", "input": {"path": str(note), "content": "hello"}}
    ready, may_go_on = threading.Event(), threading.Event()

    def boot_and_wait(**options: Any) -> AgentSession:
        agent = boot_agent(**options)
        if not ready.is_set():
            ready.set()
            assert may_go_on.wait(_WAIT_SECONDS)
        return agent

    monkeypatch.setattr("hachi.cli.gateway_runtime._base.boot_agent", boot_and_wait)
    scheduler = Scheduler(ScheduleStore(get_hachi_paths().schedules_file))
    schedule = scheduler.add(
        name="note", task=f"CALL {json.dumps(call)}", kind="interval", interval_seconds=86_400
    )
    with serve(world) as gateway:
        gateway.runtime.update_permissions({"tier": "unrestricted"})
        gateway.runtime.run_schedule_now(schedule.schedule_id)
        assert ready.wait(_WAIT_SECONDS)

        gateway.runtime.update_permissions({"tier": "sandbox"})
        may_go_on.set()
        wait_for(lambda: _outcomes(scheduler, schedule) not in ([], ["running"]), "the run ended")

    assert len(world.model.requests) > 0
    assert not note.exists()
    assert len(sql("SELECT id FROM sessions")) == 1


def _outcomes(scheduler: Scheduler, schedule: Schedule) -> list[str]:
    return [str(run.outcome) for run in scheduler.runs(schedule.schedule_id)]


@pytest.mark.usefixtures("world")
@pytest.mark.parametrize("change", ["turn off", "delete", "add"])
def test_a_chat_that_opens_while_a_tool_server_changes_has_the_change(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """BB-736: it still had the tools of a server that was turned off or deleted."""
    with running_mcp_server() as server, run_gateway() as gateway, ThreadPoolExecutor() as pool:
        shop = {"name": "shop", "transport": "http", "url": server.url}
        changes: dict[str, Callable[[], httpx.Response]] = {
            "turn off": lambda: gateway.http.post("/runtime/mcp/shop/disable"),
            "delete": lambda: gateway.http.delete("/runtime/mcp/shop"),
            "add": lambda: gateway.http.post("/runtime/mcp/register", json=shop),
        }
        gateway.runtime.update_permissions({"tier": "unrestricted"})
        if change != "add":
            changes["add"]().raise_for_status()
        ready, may_go_on = _hold_next_agent(gateway, monkeypatch)

        opening = pool.submit(gateway.open_session)
        assert ready.wait(_WAIT_SECONDS)
        changes[change]().raise_for_status()
        may_go_on.set()
        chat = opening.result(_WAIT_SECONDS)

        tools = [tool["name"] for tool in gateway.runtime._agents[chat].loop.registry.get_schemas()]
        assert any(name.startswith("shop_") for name in tools) == (change == "add")


def test_the_conversation_to_resume_is_kept_when_a_setting_is_saved_during_the_start(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-737: `hachi run --resume` began a new, empty conversation then."""
    earlier = first_run("my name is Ada")
    with run_gateway() as gateway, ThreadPoolExecutor() as pool:
        gateway.runtime._pending_resume_session_id = earlier.saved
        ready, may_go_on = _hold_next_agent(gateway, monkeypatch)
        opening = pool.submit(gateway.open_session)
        assert ready.wait(_WAIT_SECONDS)
        gateway.runtime.update_permissions({"tier": "guided"})
        may_go_on.set()

        gateway.say(opening.result(_WAIT_SECONDS), "what is my name?")

    assert world.model.user_texts() == ["my name is Ada", "what is my name?"]


@pytest.mark.usefixtures("world")
def test_a_tier_that_an_open_chat_did_not_get_is_not_reported_as_saved_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-738: the answer was 200, and the chat kept its wider tier."""

    def fail(*_args: object) -> AgentSession:
        raise sqlite3.OperationalError("database is locked")

    with run_gateway() as gateway:
        gateway.open_chats(1)
        monkeypatch.setattr(gateway.runtime, "_boot_session_agent", fail)

        answer = gateway.http.put("/config/permissions", json={"permissions": {"tier": "sandbox"}})

    assert answer.status_code == 503
    assert "1 open chat" in answer.json()["message"]


def _read_ends(message: str) -> list[tuple[object, ...]]:
    """Return when the chats with a message ended, or None for one that is open."""
    question = (
        "SELECT DISTINCT ended_at FROM sessions JOIN messages ON sessions.id = session_id"
        " WHERE content LIKE ?"
    )
    return sql(question, message)


def _hold_next_agent(
    gateway: Gateway, patch: pytest.MonkeyPatch, *, has_started: bool = True
) -> tuple[threading.Event, threading.Event]:
    """Hold the next agent when it has read the settings, right before the chat gets it.

    Args:
        gateway: The gateway.
        patch: Undoes this.
        has_started: False to hold it before it reads anything.

    Returns:
        What is set when the agent is ready, and what lets it go on.
    """
    boot = gateway.runtime._boot_session_agent
    ready, may_go_on = threading.Event(), threading.Event()

    def boot_and_wait(session_id: str, resume_session_id: str | None = None) -> AgentSession:
        is_next = not ready.is_set()
        if is_next and not has_started:
            _hold()
        agent = boot(session_id, resume_session_id)
        if is_next and has_started:
            _hold()
        return agent

    def _hold() -> None:
        ready.set()
        assert may_go_on.wait(_WAIT_SECONDS)

    patch.setattr(gateway.runtime, "_boot_session_agent", boot_and_wait)
    return ready, may_go_on


def _wake_and_wait(gateway: Gateway, run: str, message: str) -> None:
    body = {"result": {"next": message}}
    gateway.http.post(f"/runs/{run}/wake", json=body).raise_for_status()
    wait_for_status(gateway, run, "completed")
