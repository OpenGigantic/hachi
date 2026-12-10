from __future__ import annotations

import threading
import time
from typing import Any
from unittest.mock import MagicMock

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.gateway.control_plane import GatewayProtocolError


def _register(runtime: _InProcessGatewayRuntime, session_id: str, agent: Any) -> None:
    """Register a fake agent without booting a real one."""
    with runtime._agents_lock:
        runtime._agents[session_id] = agent
        runtime._chat_locks[session_id] = threading.Lock()


# ---------------------------------------------------------------------------
# GATEWAY LIFECYCLE RACE REGRESSION TESTS
# ---------------------------------------------------------------------------


class _ObservedLock:
    """Lock wrapper that signals when a named thread attempts acquisition."""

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


def test_close_connection_returns_promptly_and_defers_shutdown_until_active_chat_finishes() -> None:
    """BB-197: close returns before the active turn finishes and retires the agent later."""
    runtime = _InProcessGatewayRuntime()
    chat_entered = threading.Event()
    release_chat = threading.Event()
    shutdown_called = threading.Event()
    errors: list[BaseException] = []

    agent = MagicMock()

    def _chat(_prompt: str) -> str:
        chat_entered.set()
        assert release_chat.wait(timeout=5), "test did not release active chat"
        return "active-response"

    agent.chat.side_effect = _chat
    agent.shutdown.side_effect = shutdown_called.set
    _register(runtime, "close-A", agent)

    def _run_chat() -> None:
        try:
            runtime.chat("close-A", "active")
        except BaseException as exc:
            errors.append(exc)

    chat_thread = threading.Thread(target=_run_chat, name="close-active-chat")
    chat_thread.start()
    try:
        assert chat_entered.wait(timeout=5), "chat never entered agent"

        started = time.monotonic()
        runtime.close_connection("close-A")
        elapsed = time.monotonic() - started

        assert elapsed < 0.2, f"close_connection blocked for {elapsed:.3f}s"
        agent.loop.cancel.assert_called_once()
        assert "close-A" not in runtime._agents
        assert "close-A" not in runtime._chat_locks
        assert not shutdown_called.is_set(), "active agent was shut down before its turn ended"
        assert not any(
            thread.name == "hachi-agent-retire-close-A" for thread in threading.enumerate()
        ), "close_connection started an untracked retirement thread"
    finally:
        release_chat.set()
        chat_thread.join(timeout=5)

    assert not chat_thread.is_alive(), "active chat did not finish"
    assert not errors, f"unexpected chat errors: {errors!r}"
    assert shutdown_called.wait(timeout=5), "deferred shutdown did not run after chat finished"


def test_queued_chat_does_not_run_after_connection_close() -> None:
    """BB-197: a queued chat revalidates its session after acquiring the old lock."""
    runtime = _InProcessGatewayRuntime()
    chat_entered = threading.Event()
    release_first_chat = threading.Event()
    shutdown_called = threading.Event()
    errors: list[BaseException] = []

    agent = MagicMock()

    def _chat(prompt: str) -> str:
        if prompt == "first":
            chat_entered.set()
            assert release_first_chat.wait(timeout=5), "test did not release first chat"
        return "ok"

    agent.chat.side_effect = _chat
    agent.shutdown.side_effect = shutdown_called.set
    _register(runtime, "lifecycle-B", agent)

    observed_lock = _ObservedLock("queued-chat")
    runtime._chat_locks["lifecycle-B"] = observed_lock

    first_thread = threading.Thread(
        target=lambda: runtime.chat("lifecycle-B", "first"),
        name="first-chat",
    )

    def _queued_chat() -> None:
        try:
            runtime.chat("lifecycle-B", "queued")
        except BaseException as exc:
            errors.append(exc)

    queued_thread = threading.Thread(
        target=_queued_chat,
        name="queued-chat",
    )

    close_thread = threading.Thread(
        target=lambda: runtime.close_connection("lifecycle-B"),
        name="connection-close",
    )

    first_thread.start()
    try:
        assert chat_entered.wait(timeout=5), "first chat never entered agent"

        queued_thread.start()
        assert observed_lock.acquire_attempted.wait(timeout=5), (
            "second chat did not attempt to acquire the session lock"
        )

        close_thread.start()

        # Let close_connection remove the session from the registry before
        # releasing the active turn and its lock.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with runtime._agents_lock:
                removed = "lifecycle-B" not in runtime._agents
            if removed:
                break
            time.sleep(0.005)
        assert removed, "close_connection did not remove the session"

    finally:
        release_first_chat.set()
        first_thread.join(timeout=5)
        if queued_thread.ident is not None:
            queued_thread.join(timeout=5)
        if close_thread.ident is not None:
            close_thread.join(timeout=5)

    assert not first_thread.is_alive(), "first chat thread did not finish"
    assert not queued_thread.is_alive(), "queued chat thread did not finish"
    assert not close_thread.is_alive(), "close thread did not finish"

    assert agent.chat.call_count == 1, (
        "queued chat executed against an agent after its connection was closed"
    )
    assert len(errors) == 1 and isinstance(errors[0], GatewayProtocolError), (
        f"queued chat should fail with GatewayProtocolError; got {errors!r}"
    )
    assert shutdown_called.wait(timeout=5), "deferred shutdown did not complete"


# ---------------------------------------------------------------------------
# AGENT RELOAD LIFECYCLE REGRESSION TESTS
# ---------------------------------------------------------------------------


def test_reload_agents_returns_promptly_and_defers_old_agent_shutdown() -> None:
    """BB-197: reload publishes a replacement without waiting for the old turn."""
    runtime = _InProcessGatewayRuntime()
    chat_entered = threading.Event()
    release_chat = threading.Event()
    fresh_agent_booted = threading.Event()
    old_shutdown = threading.Event()
    errors: list[BaseException] = []

    old_agent = MagicMock()
    fresh_agent = MagicMock()

    def _chat(_prompt: str) -> str:
        chat_entered.set()
        assert release_chat.wait(timeout=5), "test did not release active chat"
        return "old-agent-response"

    old_agent.chat.side_effect = _chat
    old_agent.shutdown.side_effect = old_shutdown.set
    _register(runtime, "reload-A", old_agent)
    old_session_lock = runtime._chat_locks["reload-A"]

    fresh_chat_completed = threading.Event()
    fresh_agent.chat.side_effect = lambda _prompt: (
        fresh_chat_completed.set() or "fresh-response"
    )

    def _boot_fresh(_session_id: str) -> MagicMock:
        fresh_agent_booted.set()
        return fresh_agent

    runtime._boot_session_agent = _boot_fresh

    def _run_chat() -> None:
        try:
            runtime.chat("reload-A", "active")
        except BaseException as exc:
            errors.append(exc)

    def _run_fresh_chat() -> None:
        try:
            runtime.chat("reload-A", "fresh-turn")
        except BaseException as exc:
            errors.append(exc)

    chat_thread = threading.Thread(target=_run_chat, name="reload-active-chat")
    fresh_chat_thread = None
    chat_thread.start()
    try:
        assert chat_entered.wait(timeout=5), "chat never entered old agent"

        started = time.monotonic()
        runtime._reload_agents()
        elapsed = time.monotonic() - started

        assert fresh_agent_booted.is_set(), "fresh agent was not booted"
        assert elapsed < 0.2, f"reload blocked for {elapsed:.3f}s"
        assert runtime._agents.get("reload-A") is fresh_agent
        assert runtime._chat_locks["reload-A"] is not old_session_lock, (
            "reload reused the old session lock"
        )
        assert not old_shutdown.is_set(), "old agent was shut down during its active chat"

        # The replacement agent must accept a new turn while the old agent's
        # active turn is still blocked on the previous generation's lock.
        fresh_chat_thread = threading.Thread(
            target=_run_fresh_chat,
            name="reload-fresh-chat",
        )
        fresh_chat_thread.start()
        assert fresh_chat_completed.wait(timeout=1), (
            "fresh agent chat was blocked by the old agent's active turn"
        )
        fresh_chat_thread.join(timeout=1)
        assert not fresh_chat_thread.is_alive(), "fresh agent chat did not finish"
        fresh_agent.chat.assert_called_once_with("fresh-turn")
    finally:
        release_chat.set()
        chat_thread.join(timeout=5)
        if fresh_chat_thread is not None:
            fresh_chat_thread.join(timeout=5)

    assert not chat_thread.is_alive(), "active chat did not finish"
    assert fresh_chat_thread is None or not fresh_chat_thread.is_alive()
    assert not errors, f"unexpected chat errors: {errors!r}"
    assert old_shutdown.wait(timeout=5), "old agent was not retired after chat finished"
    assert runtime._agents.get("reload-A") is fresh_agent




# ---------------------------------------------------------------------------
# REGISTRATION AND REHYDRATION LIFECYCLE REGRESSION TESTS
# ---------------------------------------------------------------------------

def test_register_connection_waits_for_active_chat_before_retiring_old_agent() -> None:
    """BB-197: registration retires the prior agent after its active turn finishes."""
    runtime = _InProcessGatewayRuntime()
    chat_entered = threading.Event()
    release_chat = threading.Event()
    fresh_booted = threading.Event()
    old_shutdown = threading.Event()
    errors: list[BaseException] = []

    old_agent = MagicMock()
    fresh_agent = MagicMock()
    old_agent.shutdown.side_effect = old_shutdown.set

    def _chat(_prompt: str) -> str:
        chat_entered.set()
        assert release_chat.wait(timeout=5)
        return "old-response"

    old_agent.chat.side_effect = _chat
    _register(runtime, "register-A", old_agent)

    def _boot(
        _session_id: str, resume_session_id: str | None = None
    ) -> MagicMock:
        fresh_booted.set()
        return fresh_agent

    runtime._boot_session_agent = _boot

    chat_thread = threading.Thread(
        target=lambda: runtime.chat("register-A", "active"),
        name="register-active-chat",
    )

    def _register_new() -> None:
        try:
            runtime.register_connection("register-A", None)
        except BaseException as exc:
            errors.append(exc)

    register_thread = threading.Thread(target=_register_new, name="register-replacement")

    chat_thread.start()
    try:
        assert chat_entered.wait(timeout=5), "old chat did not start"
        register_thread.start()
        assert fresh_booted.wait(timeout=5), "replacement agent did not boot"

        register_thread.join(timeout=0.2)
        assert register_thread.is_alive(), "registration did not wait for active chat"
        assert not old_shutdown.is_set(), "old agent shut down during active chat"
        assert runtime._agents.get("register-A") is old_agent
    finally:
        release_chat.set()
        chat_thread.join(timeout=5)
        if register_thread.ident is not None:
            register_thread.join(timeout=5)

    assert not chat_thread.is_alive()
    assert not register_thread.is_alive()
    assert not errors, f"thread errors: {errors!r}"
    assert old_shutdown.is_set()
    assert runtime._agents.get("register-A") is fresh_agent


def test_rehydrate_session_waits_for_active_chat_before_retiring_old_agent() -> None:
    """BB-197: rehydration retires the prior agent after its active turn finishes."""
    runtime = _InProcessGatewayRuntime()
    chat_entered = threading.Event()
    release_chat = threading.Event()
    fresh_booted = threading.Event()
    old_shutdown = threading.Event()
    errors: list[BaseException] = []

    old_agent = MagicMock()
    fresh_agent = MagicMock()
    old_agent.shutdown.side_effect = old_shutdown.set

    def _chat(_prompt: str) -> str:
        chat_entered.set()
        assert release_chat.wait(timeout=5)
        return "old-response"

    old_agent.chat.side_effect = _chat
    _register(runtime, "rehydrate-A", old_agent)

    def _boot(
        _session_id: str, resume_session_id: str | None = None
    ) -> MagicMock:
        fresh_booted.set()
        return fresh_agent

    runtime._boot_session_agent = _boot

    chat_thread = threading.Thread(
        target=lambda: runtime.chat("rehydrate-A", "active"),
        name="rehydrate-active-chat",
    )

    def _rehydrate() -> None:
        try:
            runtime.rehydrate_session("rehydrate-A")
        except BaseException as exc:
            errors.append(exc)

    rehydrate_thread = threading.Thread(target=_rehydrate, name="rehydrate-replacement")

    chat_thread.start()
    try:
        assert chat_entered.wait(timeout=5), "old chat did not start"
        rehydrate_thread.start()
        assert fresh_booted.wait(timeout=5), "rehydrated agent did not boot"

        rehydrate_thread.join(timeout=0.2)
        assert rehydrate_thread.is_alive(), "rehydration did not wait for active chat"
        assert not old_shutdown.is_set(), "old agent shut down during active chat"
        assert runtime._agents.get("rehydrate-A") is old_agent
    finally:
        release_chat.set()
        chat_thread.join(timeout=5)
        if rehydrate_thread.ident is not None:
            rehydrate_thread.join(timeout=5)

    assert not chat_thread.is_alive()
    assert not rehydrate_thread.is_alive()
    assert not errors, f"thread errors: {errors!r}"
    assert old_shutdown.is_set()
    assert runtime._agents.get("rehydrate-A") is fresh_agent


def test_close_during_registration_boot_does_not_resurrect_session() -> None:
    """BB-197: closing during registration prevents a late boot from reviving it."""
    runtime = _InProcessGatewayRuntime()
    boot_entered = threading.Event()
    release_boot = threading.Event()
    fresh_shutdown = threading.Event()
    errors: list[BaseException] = []

    fresh_agent = MagicMock()
    fresh_agent.shutdown.side_effect = fresh_shutdown.set

    def _boot(
        _session_id: str, resume_session_id: str | None = None
    ) -> MagicMock:
        boot_entered.set()
        assert release_boot.wait(timeout=5)
        return fresh_agent

    runtime._boot_session_agent = _boot

    def _register() -> None:
        try:
            runtime.register_connection("register-close-A", None)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=_register, name="register-during-close")
    thread.start()

    try:
        assert boot_entered.wait(timeout=5), "registration boot did not start"
        runtime.close_connection("register-close-A")
    finally:
        release_boot.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert not errors, f"thread errors: {errors!r}"
    assert "register-close-A" not in runtime._agents
    assert fresh_shutdown.is_set(), "orphaned booted agent was not shut down"


def test_close_during_rehydration_boot_does_not_resurrect_session() -> None:
    """BB-197: closing during rehydration prevents a late boot from reviving it."""
    runtime = _InProcessGatewayRuntime()
    boot_entered = threading.Event()
    release_boot = threading.Event()
    fresh_shutdown = threading.Event()
    results: list[Any] = []
    errors: list[BaseException] = []

    fresh_agent = MagicMock()
    fresh_agent.shutdown.side_effect = fresh_shutdown.set

    def _boot(
        _session_id: str, resume_session_id: str | None = None
    ) -> MagicMock:
        boot_entered.set()
        assert release_boot.wait(timeout=5)
        return fresh_agent

    runtime._boot_session_agent = _boot

    def _rehydrate() -> None:
        try:
            results.append(runtime.rehydrate_session("rehydrate-close-A"))
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=_rehydrate, name="rehydrate-during-close")
    thread.start()

    try:
        assert boot_entered.wait(timeout=5), "rehydration boot did not start"
        runtime.close_connection("rehydrate-close-A")
    finally:
        release_boot.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert not errors, f"thread errors: {errors!r}"
    assert results == [None]
    assert "rehydrate-close-A" not in runtime._agents
    assert fresh_shutdown.is_set(), "orphaned rehydrated agent was not shut down"

def test_close_connection_swallows_and_logs_shutdown_failure() -> None:
    """BB-197: a shutdown failure is logged and does not escape the cleanup path."""
    import logging

    runtime = _InProcessGatewayRuntime()
    shutdown_attempted = threading.Event()
    warning_emitted = threading.Event()
    agent = MagicMock()
    logger = logging.getLogger("hachi.cli.gateway_runtime._base")

    class _WarningSignalHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if (
                record.levelno >= logging.WARNING
                and "Agent shutdown failed" in record.getMessage()
                and record.exc_info is not None
                    and "simulated shutdown failure" in str(record.exc_info[1])
            ):
                warning_emitted.set()

    handler = _WarningSignalHandler()
    logger.addHandler(handler)

    def _raise_shutdown() -> None:
        shutdown_attempted.set()
        raise RuntimeError("simulated shutdown failure")

    agent.shutdown.side_effect = _raise_shutdown
    _register(runtime, "shutdown-failure", agent)

    try:
        runtime.close_connection("shutdown-failure")
        assert shutdown_attempted.wait(timeout=5), (
            "deferred shutdown was not attempted"
        )
        assert warning_emitted.wait(timeout=5), (
            "shutdown failure was not logged"
        )
    finally:
        logger.removeHandler(handler)

    assert agent.shutdown.call_count == 1
    assert "shutdown-failure" not in runtime._agents
