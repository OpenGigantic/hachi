"""Concurrency guarantees for _InProcessGatewayRuntime.

Three assertions:
1. Same-session: concurrent chat() calls are serialized. The second starts only
   after the first finishes (no interleaving of entry/exit timestamps).
2. Different-sessions: chat() calls on separate sessions CAN overlap. Their
   execution interleaves, proving no global lock was introduced.
3. A burst of independent sessions all reaches chat() concurrently.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

# We import the class under test directly; no real LLM involved.
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SLEEP = 0.05  # seconds each fake chat() "works"; short but enough to interleave


@dataclass
class _CallRecord:
    """Thread-safe log of (entry_time, exit_time) pairs per session."""

    entries: list[float] = field(default_factory=list)
    exits: list[float] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, session_id: str) -> None:  # noqa: ARG002 (kept for readability)
        t_enter = time.monotonic()
        time.sleep(SLEEP)
        t_exit = time.monotonic()
        with self.lock:
            self.entries.append(t_enter)
            self.exits.append(t_exit)


def _make_fake_agent(recorder: _CallRecord, session_id: str) -> MagicMock:
    """Return a mock AgentSession whose .chat() records entry/exit timing."""
    agent = MagicMock()
    agent.chat.side_effect = lambda _prompt: recorder.record(session_id) or "ok"
    agent.shutdown.return_value = None
    return agent


def _register(runtime: _InProcessGatewayRuntime, session_id: str, agent: Any) -> None:
    """Inject a fake agent into the runtime without booting a real one."""
    with runtime._agents_lock:
        runtime._agents[session_id] = agent
        if session_id not in runtime._chat_locks:
            runtime._chat_locks[session_id] = threading.Lock()


# ---------------------------------------------------------------------------
# Test 1: same session: calls must NOT overlap
# ---------------------------------------------------------------------------


class TestSameSessionSerialized:
    def test_two_concurrent_chats_do_not_overlap(self) -> None:
        """Two threads calling chat() on the same session must be serialized.

        If serialized, the earlier call's exit_time < later call's entry_time.
        If they overlapped, both entry_times would be within SLEEP of each other
        and at least one exit_time would precede the other's entry_time.
        """
        runtime = _InProcessGatewayRuntime()
        recorder = _CallRecord()
        session_id = "session-A"
        _register(runtime, session_id, _make_fake_agent(recorder, session_id))

        barrier = threading.Barrier(2)

        def _chat() -> None:
            barrier.wait()  # start both threads simultaneously
            runtime.chat(session_id, "hello")

        t1 = threading.Thread(target=_chat)
        t2 = threading.Thread(target=_chat)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        assert len(recorder.entries) == 2, "Expected exactly two recorded calls"
        assert len(recorder.exits) == 2

        # Sort by entry time to compare first vs second.
        pairs = sorted(zip(recorder.entries, recorder.exits, strict=True))
        first_exit = pairs[0][1]
        second_entry = pairs[1][0]

        assert first_exit <= second_entry, (
            f"Calls overlapped: first exited at {first_exit:.4f} but second entered "
            f"at {second_entry:.4f} (overlap = {first_exit - second_entry:.4f}s)"
        )


# ---------------------------------------------------------------------------
# Test 2: different sessions: calls MUST overlap (no global lock)
# ---------------------------------------------------------------------------


class TestDifferentSessionsConcurrent:
    def test_burst_of_sessions_runs_concurrently(self) -> None:
        """A burst of independent sessions must not be serialized by a global lock."""
        session_count = 12
        runtime = _InProcessGatewayRuntime()
        start_together = threading.Barrier(session_count, timeout=5)

        def _chat(_prompt: str) -> str:
            start_together.wait()
            return "ok"

        for index in range(session_count):
            agent = MagicMock()
            agent.chat.side_effect = _chat
            agent.shutdown.return_value = None
            _register(runtime, f"session-{index}", agent)

        session_ids = [f"session-{index}" for index in range(session_count)]

        def _run_session(session_id: str) -> str:
            return runtime.chat(session_id, "hello")

        with ThreadPoolExecutor(max_workers=session_count) as executor:
            results = list(executor.map(_run_session, session_ids))

        assert results == ["ok"] * session_count

    def test_two_sessions_run_concurrently(self) -> None:
        """Two threads chatting on DIFFERENT sessions must be able to run in parallel.

        We measure wall-clock time: if sessions were serialized by a global lock,
        total time ≈ 2 * SLEEP.  Concurrent execution takes ≈ SLEEP.
        We allow up to 1.7 * SLEEP as the pass threshold (generous for slow CI).
        """
        runtime = _InProcessGatewayRuntime()
        recorder_a = _CallRecord()
        recorder_b = _CallRecord()

        _register(runtime, "session-A", _make_fake_agent(recorder_a, "session-A"))
        _register(runtime, "session-B", _make_fake_agent(recorder_b, "session-B"))

        barrier = threading.Barrier(2)
        results: dict[str, float] = {}

        def _chat_a() -> None:
            barrier.wait()
            t0 = time.monotonic()
            runtime.chat("session-A", "hello")
            results["a"] = time.monotonic() - t0

        def _chat_b() -> None:
            barrier.wait()
            t0 = time.monotonic()
            runtime.chat("session-B", "hello")
            results["b"] = time.monotonic() - t0

        t1 = threading.Thread(target=_chat_a)
        t2 = threading.Thread(target=_chat_b)
        t_start = time.monotonic()
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        wall_time = time.monotonic() - t_start

        # Verify both calls completed.
        assert len(recorder_a.entries) == 1
        assert len(recorder_b.entries) == 1

        # Wall-clock must be well under 2 * SLEEP, meaning they ran concurrently.
        assert wall_time < 1.7 * SLEEP, (
            f"Sessions appear to have been serialized: wall_time={wall_time:.4f}s, "
            f"expected < {1.7 * SLEEP:.4f}s (2 * SLEEP = {2 * SLEEP:.4f}s)"
        )

    def test_interleaving_of_entry_exit_timestamps(self) -> None:
        """Verify overlap via raw timestamps: session-B enters before session-A exits."""
        runtime = _InProcessGatewayRuntime()
        # Shared recorder to capture cross-session ordering.
        global_entries: list[tuple[str, float]] = []
        global_exits: list[tuple[str, float]] = []
        lock = threading.Lock()

        def _make_agent(sid: str) -> MagicMock:
            agent = MagicMock()

            def _side(prompt: str) -> str:  # noqa: ARG001
                t_in = time.monotonic()
                time.sleep(SLEEP)
                t_out = time.monotonic()
                with lock:
                    global_entries.append((sid, t_in))
                    global_exits.append((sid, t_out))
                return "ok"

            agent.chat.side_effect = _side
            agent.shutdown.return_value = None
            return agent

        _register(runtime, "session-X", _make_agent("session-X"))
        _register(runtime, "session-Y", _make_agent("session-Y"))

        barrier = threading.Barrier(2)

        def _go(sid: str) -> None:
            barrier.wait()
            runtime.chat(sid, "hi")

        threads = [threading.Thread(target=_go, args=(s,)) for s in ("session-X", "session-Y")]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5)

        assert len(global_entries) == 2, "Both sessions must have been called"

        by_entry = sorted(global_entries, key=lambda x: x[1])
        by_exit = {sid: t for sid, t in global_exits}

        first_sid = by_entry[0][0]
        second_sid = by_entry[1][0]
        second_entry_t = by_entry[1][1]
        first_exit_t = by_exit[first_sid]

        # For concurrent execution, the second session enters BEFORE the first exits.
        assert second_entry_t < first_exit_t, (
            f"Sessions did NOT overlap: {second_sid} entered at {second_entry_t:.4f} "
            f"but {first_sid} didn't exit until {first_exit_t:.4f}"
        )


# ---------------------------------------------------------------------------
# Test 3: lock cleanup on close_connection
# ---------------------------------------------------------------------------


class TestLockCleanup:
    def test_close_connection_removes_chat_lock(self) -> None:
        """close_connection() must drop the per-session lock to avoid a leak."""
        runtime = _InProcessGatewayRuntime()
        agent = MagicMock()
        agent.shutdown.return_value = None
        _register(runtime, "session-Z", agent)

        assert "session-Z" in runtime._chat_locks
        runtime.close_connection("session-Z")
        assert "session-Z" not in runtime._chat_locks
        assert "session-Z" not in runtime._agents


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

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_args):
        self.release()


def test_close_connection_returns_promptly_and_defers_shutdown_until_active_chat_finishes() -> None:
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
    finally:
        release_chat.set()
        chat_thread.join(timeout=5)

    assert not chat_thread.is_alive(), "active chat did not finish"
    assert not errors, f"unexpected chat errors: {errors!r}"
    assert shutdown_called.wait(timeout=5), "deferred shutdown did not run after chat finished"


def test_queued_chat_does_not_run_after_connection_close() -> None:
    """A queued chat must revalidate its session after acquiring the old lock."""
    from hachi.gateway.control_plane import GatewayProtocolError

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

    def _boot(_session_id: str, resume_session_id=None):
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

    def _boot(_session_id: str, resume_session_id=None):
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
    runtime = _InProcessGatewayRuntime()
    boot_entered = threading.Event()
    release_boot = threading.Event()
    fresh_shutdown = threading.Event()
    errors: list[BaseException] = []

    fresh_agent = MagicMock()
    fresh_agent.shutdown.side_effect = fresh_shutdown.set

    def _boot(_session_id: str, resume_session_id=None):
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
    runtime = _InProcessGatewayRuntime()
    boot_entered = threading.Event()
    release_boot = threading.Event()
    fresh_shutdown = threading.Event()
    results: list[Any] = []
    errors: list[BaseException] = []

    fresh_agent = MagicMock()
    fresh_agent.shutdown.side_effect = fresh_shutdown.set

    def _boot(_session_id: str, resume_session_id=None):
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
    """A shutdown failure must not escape the deferred cleanup thread."""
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
