from __future__ import annotations

import threading
from typing import Any
from unittest.mock import MagicMock

import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime


def _register(runtime: _InProcessGatewayRuntime, session_id: str, agent: Any) -> None:
    """Register a fake agent without booting a real one."""
    with runtime._agents_lock:
        runtime._agents[session_id] = agent
        runtime._chat_locks[session_id] = threading.Lock()


class _ObservedLock:
    """Signal when the named thread attempts to acquire the session lock."""

    def __init__(self, observed_thread: str) -> None:
        self._lock = threading.Lock()
        self.observed_thread = observed_thread
        self.acquire_attempted = threading.Event()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if threading.current_thread().name == self.observed_thread:
            self.acquire_attempted.set()
        if timeout == -1:
            return self._lock.acquire(blocking)
        return self._lock.acquire(blocking, timeout)

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> _ObservedLock:
        self.acquire()
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()


def test_close_while_register_holds_lock_shuts_down_new_agent() -> None:
    """BB-220: close during replacement cleanup retires the replacement agent."""
    runtime = _InProcessGatewayRuntime()
    old_agent = MagicMock()
    new_agent = MagicMock()
    old_shutdown_started = threading.Event()
    release_old_shutdown = threading.Event()

    def _shutdown_old() -> None:
        old_shutdown_started.set()
        assert release_old_shutdown.wait(timeout=5), "test did not release old shutdown"

    old_agent.shutdown.side_effect = _shutdown_old
    _register(runtime, "register-close-race", old_agent)
    runtime._boot_session_agent = lambda *_args, **_kwargs: new_agent

    register_thread = threading.Thread(
        target=runtime.register_connection,
        args=("register-close-race", None),
        name="register-close-race",
    )
    register_thread.start()
    try:
        assert old_shutdown_started.wait(timeout=5), "old agent shutdown did not start"
        runtime.close_connection("register-close-race")
    finally:
        release_old_shutdown.set()
        register_thread.join(timeout=5)

    assert not register_thread.is_alive(), "registration did not finish"
    assert new_agent.shutdown.call_count == 1
    assert "register-close-race" not in runtime._agents


def test_turn_queued_during_reload_runs_on_new_agent_after_old_turn() -> None:
    """BB-220: a queued turn survives reload and stays serialized with its predecessor."""
    runtime = _InProcessGatewayRuntime()
    old_agent = MagicMock()
    new_agent = MagicMock()
    old_chat_started = threading.Event()
    release_old_chat = threading.Event()
    old_shutdown = threading.Event()
    fresh_chat_started = threading.Event()
    results: dict[str, str] = {}
    errors: list[BaseException] = []

    def _old_chat(_prompt: str, *, turn: object = None) -> str:
        old_chat_started.set()
        assert release_old_chat.wait(timeout=5), "test did not release old chat"
        return "old-response"

    old_agent.chat.side_effect = _old_chat
    old_agent.shutdown.side_effect = old_shutdown.set
    new_agent.chat.side_effect = lambda _prompt, *, turn=None: (
        fresh_chat_started.set() or "new-response"
    )
    _register(runtime, "reload-queued-race", old_agent)
    session_lock = _ObservedLock("reload-queued-chat")
    runtime._chat_locks["reload-queued-race"] = session_lock
    runtime._boot_session_agent = lambda *_args, **_kwargs: new_agent

    def _run_chat(key: str, prompt: str) -> None:
        try:
            results[key] = runtime.chat("reload-queued-race", prompt)
        except BaseException as exc:
            errors.append(exc)

    active_thread = threading.Thread(
        target=_run_chat,
        args=("active", "active-turn"),
        name="reload-active-chat",
    )
    queued_thread = threading.Thread(
        target=_run_chat,
        args=("queued", "queued-turn"),
        name="reload-queued-chat",
    )
    active_thread.start()
    try:
        assert old_chat_started.wait(timeout=5), "old chat did not start"
        queued_thread.start()
        assert session_lock.acquire_attempted.wait(timeout=5), (
            "queued chat did not attempt to acquire the session lock"
        )

        runtime._reload_agents()

        assert runtime._agents["reload-queued-race"] is new_agent
        assert runtime._chat_locks["reload-queued-race"] is session_lock
        assert not fresh_chat_started.is_set(), "new turn overlapped the active old turn"
    finally:
        release_old_chat.set()
        active_thread.join(timeout=5)
        if queued_thread.ident is not None:
            queued_thread.join(timeout=5)

    assert not active_thread.is_alive(), "active chat did not finish"
    assert not queued_thread.is_alive(), "queued chat did not finish"
    assert not errors, f"unexpected chat errors: {errors!r}"
    assert results == {"active": "old-response", "queued": "new-response"}
    assert old_shutdown.wait(timeout=5), "old agent was not retired after both turns"
    old_agent.chat.assert_called_once_with("active-turn", turn=None)
    new_agent.chat.assert_called_once_with("queued-turn", turn=None)


def test_multiple_reloads_retire_every_old_agent_after_active_turn() -> None:
    """BB-220: repeated reloads retain each agent until the active turn ends."""
    runtime = _InProcessGatewayRuntime()
    first_agent = MagicMock()
    second_agent = MagicMock()
    third_agent = MagicMock()
    active_chat_started = threading.Event()
    release_active_chat = threading.Event()
    first_shutdown = threading.Event()
    second_shutdown = threading.Event()
    errors: list[BaseException] = []

    def _active_chat(_prompt: str, *, turn: object = None) -> str:
        active_chat_started.set()
        assert release_active_chat.wait(timeout=5), "test did not release active chat"
        return "active-response"

    first_agent.chat.side_effect = _active_chat
    first_agent.shutdown.side_effect = first_shutdown.set
    second_agent.shutdown.side_effect = second_shutdown.set
    _register(runtime, "reload-twice", first_agent)
    runtime._boot_session_agent = lambda *_args, **_kwargs: second_agent

    def _run_chat() -> None:
        try:
            runtime.chat("reload-twice", "active-turn")
        except BaseException as exc:
            errors.append(exc)

    active_thread = threading.Thread(target=_run_chat, name="reload-twice-active-chat")
    active_thread.start()
    try:
        assert active_chat_started.wait(timeout=5), "active chat did not start"
        runtime._reload_agents()
        runtime._boot_session_agent = lambda *_args, **_kwargs: third_agent
        runtime._reload_agents()

        assert runtime._agents["reload-twice"] is third_agent
        assert not first_shutdown.is_set()
        assert not second_shutdown.is_set()
    finally:
        release_active_chat.set()
        active_thread.join(timeout=5)

    assert not active_thread.is_alive(), "active chat did not finish"
    assert not errors, f"unexpected chat errors: {errors!r}"
    assert first_shutdown.wait(timeout=5), "first replaced agent was not shut down"
    assert second_shutdown.wait(timeout=5), "second replaced agent was not shut down"


def test_failed_registration_removes_unpublished_session_state() -> None:
    """BB-220: a failed registration removes its unpublished session metadata."""
    runtime = _InProcessGatewayRuntime()

    def _failed_boot(_session_id: str, resume_session_id: str | None = None) -> Any:
        raise RuntimeError("agent boot failed")

    runtime._boot_session_agent = _failed_boot

    with pytest.raises(RuntimeError, match="agent boot failed"):
        runtime.register_connection("failed-registration", None)

    assert "failed-registration" not in runtime._agents
    assert "failed-registration" not in runtime._chat_locks
    assert "failed-registration" not in runtime._session_lifecycle_tokens


def test_failed_rehydration_removes_unpublished_session_state() -> None:
    """BB-220: a failed rehydration removes its unpublished session metadata."""
    runtime = _InProcessGatewayRuntime()

    def _failed_boot(_session_id: str, resume_session_id: str | None = None) -> Any:
        raise RuntimeError("agent boot failed")

    runtime._boot_session_agent = _failed_boot

    assert runtime.rehydrate_session("failed-rehydration") is None

    assert "failed-rehydration" not in runtime._agents
    assert "failed-rehydration" not in runtime._chat_locks
    assert "failed-rehydration" not in runtime._session_lifecycle_tokens
