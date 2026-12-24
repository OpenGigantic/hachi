"""A setting that is saved while chats rest, come back, or end, or another one is saved.

Each open chat gets a new agent then, which takes a moment. It takes the time of its tool
servers too, so the chats can change in the meantime.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest

from hachi.gateway.orchestrator import AgentSession
from tests.integration.gateway_restarts import Gateway, World, run_gateway, sql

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
