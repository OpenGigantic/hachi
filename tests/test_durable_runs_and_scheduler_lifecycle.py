"""Regression tests for Wave 2 PR 1: durable run atomicity, resolvers, recovery, and locking."""

from __future__ import annotations

import datetime
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from hachi.cli.gateway_runtime import _base as runtime_base
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.gateway_server import _build_gateway_control_plane
from hachi.core.agent import SuspendWorkflow
from hachi.core.events import EventBus, RuntimeEvent, now_iso
from hachi.core.runtime.resume import resume_run
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.core.runtime.waits import WaitConditionRegistry
from hachi.gateway.orchestrator import AgentSession, _boot_recover_runs, _sweep_once
from hachi.jobs.queue import InMemoryJobQueue, JobRegistry

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


class _LockCheckingAgent:
    """Agent stub that detects overlapping concurrent chat() invocations."""

    def __init__(self) -> None:
        self._in_chat = False
        self._guard = threading.Lock()
        self.overlap_detected = False
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []

    def chat(self, prompt: str, **_kwargs: Any) -> str:
        with self._guard:
            if self._in_chat:
                self.overlap_detected = True
            self._in_chat = True
        try:
            self.calls.append(prompt)
            if prompt == "hold":
                self.entered.set()
                self.release.wait(timeout=5.0)
            return f"reply:{prompt}"
        finally:
            with self._guard:
                self._in_chat = False

    def shutdown(self) -> None:
        return None


def test_claim_waiting_is_atomic_across_concurrent_resume_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent resume_run calls on one WAITING run must execute _do_resume exactly once."""
    store = RunStateStore(db_path=tmp_path / "runs.db")
    run = RunState(
        run_id="run-atomic-1",
        session_id="sess-atomic",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=WaitKind.USER, key="k1", created_at=now_iso()),
        resume_cursor=1,
        updated_at=now_iso(),
    )
    store.upsert(run)

    # Verify RunStateStore exposes an atomic claim_waiting method.
    assert hasattr(store, "claim_waiting"), "RunStateStore must provide atomic claim_waiting()"

    barrier = threading.Barrier(2, timeout=5.0)
    calls: list[str] = []
    calls_lock = threading.Lock()

    orig_get = store.get

    def _racy_get(run_id: str) -> RunState | None:
        res = orig_get(run_id)
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return res

    monkeypatch.setattr(store, "get", _racy_get)
    monkeypatch.setattr("hachi.core.runtime.store.RunStateStore", lambda: store)

    def _fake_do_resume(session_id: str, _ctx: dict[str, Any], _cursor: int) -> str:
        with calls_lock:
            calls.append(session_id)
        time.sleep(0.05)
        return "resumed-once"

    monkeypatch.setattr("hachi.core.runtime.resume._do_resume", _fake_do_resume)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(resume_run, "run-atomic-1", {"ok": True})
        f2 = pool.submit(resume_run, "run-atomic-1", {"ok": True})
        results = [f1.result(timeout=5), f2.result(timeout=5)]

    store.close()
    assert len(calls) == 1, f"Expected 1 resume execution, saw {len(calls)}"
    assert "resumed-once" in results
    assert any(r.startswith("no-op:") for r in results)


def test_persist_suspended_run_records_turn_cursor_and_crash_recovery_actually_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Suspended runs persist resume_cursor >= 1, and recovery resets RUNNING->WAITING."""
    store = RunStateStore(db_path=tmp_path / "runs.db")
    wait_reg = WaitConditionRegistry()
    sess = AgentSession.__new__(AgentSession)
    sess._session_id = "sess-cursor"
    sess._emit_event = lambda *_a, **_k: None
    sess.loop = SimpleNamespace(
        last_suspend=SuspendWorkflow("wait", wait_kind="user", wait_key="req-1")
    )
    sess.memory = SimpleNamespace(
        messages=[
            SimpleNamespace(role="user", content="first"),
            SimpleNamespace(role="assistant", content="resp1"),
            SimpleNamespace(role="user", content="second"),
        ]
    )

    with (
        patch("hachi.core.runtime.store.RunStateStore", return_value=store),
        patch("hachi.core.runtime.waits.get_wait_registry", return_value=wait_reg),
    ):
        sess._persist_suspended_run_if_any(turn_id="t-2")

    persisted = store.waiting()[0]
    assert persisted.resume_cursor >= 2

    # Simulate a crash mid-resume: run is stuck in RUNNING with resume_cursor > 0.
    crashed = persisted.model_copy(update={"status": RunStatus.RUNNING})
    store.upsert(crashed)

    queue = InMemoryJobQueue()
    with patch("hachi.core.runtime.store.RunStateStore", return_value=store):
        _boot_recover_runs(queue, JobRegistry(), wait_reg, lambda *_a, **_k: None)

    pending = queue.get_pending(limit=10)
    assert len(pending) == 1
    assert pending[0].handler_name == "resume_run"

    # The recovered run must be back in WAITING so resume_run actually executes it.
    recovered = store.get(persisted.run_id)
    assert recovered is not None
    assert recovered.status == RunStatus.WAITING

    monkeypatch.setattr("hachi.core.runtime.store.RunStateStore", lambda: store)
    monkeypatch.setattr("hachi.core.runtime.resume._do_resume", lambda *_a: "recovered-ok")
    outcome = resume_run(persisted.run_id, {"reason": "crash_recovery"})
    store.close()
    assert outcome == "recovered-ok"


def test_sweep_once_wakes_due_time_waits_without_timeout_at_and_dedups(
    tmp_path: Path,
) -> None:
    """WaitKind.TIME runs past their ISO key are woken once even when timeout_at=None."""
    store = RunStateStore(db_path=tmp_path / "runs.db")
    wait_reg = WaitConditionRegistry()
    past_iso = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=5)).isoformat()
    future_iso = (datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)).isoformat()

    due_run = RunState(
        run_id="run-time-due",
        session_id="sess-time",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=WaitKind.TIME, key=past_iso, created_at=past_iso, timeout_at=None),
        resume_cursor=1,
        updated_at=past_iso,
    )
    future_run = RunState(
        run_id="run-time-future",
        session_id="sess-time",
        status=RunStatus.WAITING,
        wait=WaitCondition(
            kind=WaitKind.TIME, key=future_iso, created_at=past_iso, timeout_at=None
        ),
        resume_cursor=1,
        updated_at=past_iso,
    )
    store.upsert(due_run)
    store.upsert(future_run)
    wait_reg.arm(due_run.run_id, due_run.wait)  # type: ignore[arg-type]
    wait_reg.arm(future_run.run_id, future_run.wait)  # type: ignore[arg-type]

    queue = InMemoryJobQueue()
    with patch("hachi.core.runtime.waits.get_wait_registry", return_value=wait_reg):
        first = _sweep_once(queue, store=store)
        second = _sweep_once(queue, store=store)

    store.close()
    assert first == ["run-time-due"]
    assert second == []
    jobs = queue.get_pending(limit=10)
    assert len(jobs) == 1
    assert jobs[0].payload["run_id"] == "run-time-due"
    assert jobs[0].payload["result"]["reason"] == "time_reached"


def test_event_wait_bridge_wakes_matching_event_wait_once() -> None:
    """Publishing a matching RuntimeEvent on EventBus enqueues one resume_run job."""
    from hachi.core.runtime.resolvers import EventWaitBridge

    bus = EventBus()
    wait_reg = WaitConditionRegistry()
    queue = InMemoryJobQueue()
    wait_reg.arm(
        "run-evt-1",
        WaitCondition(kind=WaitKind.EVENT, key="deploy.*", created_at=now_iso()),
    )

    bridge = EventWaitBridge(bus, wait_reg, queue)
    bridge.start()
    try:
        bus.publish(RuntimeEvent(name="other.event", payload={}, timestamp=now_iso()))
        assert queue.get_pending(limit=10) == []

        bus.publish(
            RuntimeEvent(name="deploy.finished", payload={"sha": "abc123"}, timestamp=now_iso())
        )
        # Duplicate event must not enqueue a second wake job.
        bus.publish(
            RuntimeEvent(name="deploy.finished", payload={"sha": "def456"}, timestamp=now_iso())
        )
    finally:
        bridge.stop()

    jobs = queue.get_pending(limit=10)
    assert len(jobs) == 1
    assert jobs[0].handler_name == "resume_run"
    assert jobs[0].payload["run_id"] == "run-evt-1"
    assert jobs[0].payload["result"]["event_name"] == "deploy.finished"
    assert jobs[0].payload["result"]["payload"] == {"sha": "abc123"}


def test_do_resume_serializes_with_chat_lock_and_registers_rehydrated_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hot resume respects _chat_locks; cold rehydration registers session in control plane."""
    store = RunStateStore(db_path=tmp_path / "runs.db")
    runtime = _InProcessGatewayRuntime()
    cp = _build_gateway_control_plane(runtime=runtime, support=runtime)
    monkeypatch.setattr("hachi.core.runtime.store.RunStateStore", lambda: store)
    monkeypatch.setattr(runtime_base, "_ACTIVE_RUNTIME", runtime)

    # 1. Hot path: hold _chat_locks['sess-hot'] via runtime.chat; resume_run must serialize.
    hot_agent = _LockCheckingAgent()
    runtime._agents["sess-hot"] = hot_agent  # type: ignore[assignment]
    runtime._chat_locks["sess-hot"] = threading.Lock()
    hot_run = RunState(
        run_id="run-hot-lock",
        session_id="sess-hot",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=WaitKind.USER, key="ok", created_at=now_iso()),
        resume_cursor=1,
        updated_at=now_iso(),
    )
    store.upsert(hot_run)

    with ThreadPoolExecutor(max_workers=2) as pool:
        chat_fut = pool.submit(runtime.chat, "sess-hot", "hold")
        assert hot_agent.entered.wait(timeout=3.0)
        resume_fut = pool.submit(resume_run, "run-hot-lock", {"approved": True})
        time.sleep(0.05)
        hot_agent.release.set()
        assert chat_fut.result(timeout=5.0) == "reply:hold"
        assert resume_fut.result(timeout=5.0).startswith("reply:[RESUME]")

    assert hot_agent.overlap_detected is False

    # 2. Cold path: rehydrate registers sess-cold in GatewayControlPlane._connections.
    cold_agent = _LockCheckingAgent()
    monkeypatch.setattr(
        "hachi.cli.gateway_runtime._base.boot_agent",
        lambda **_kw: cold_agent,
    )
    cold_run = RunState(
        run_id="run-cold-conn",
        session_id="sess-cold",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=WaitKind.USER, key="ok2", created_at=now_iso()),
        resume_cursor=1,
        updated_at=now_iso(),
    )
    store.upsert(cold_run)

    reply = resume_run("run-cold-conn", {"approved": True})
    assert reply.startswith("reply:[RESUME]")

    # Subsequent send_message through GatewayControlPlane must succeed (not SessionExpiredError).
    followup = cp.send_message(session_id="sess-cold", prompt="follow up")
    store.close()
    assert followup["response"] == "reply:follow up"


def test_gateway_boot_recovers_waiting_runs_before_first_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Building the gateway with durable_handlers=True re-arms WAITING runs at boot."""
    store = RunStateStore(db_path=tmp_path / "runs.db")
    run = RunState(
        run_id="run-boot-1",
        session_id="sess-boot",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=WaitKind.EVENT, key="build.done", created_at=now_iso()),
        resume_cursor=1,
        updated_at=now_iso(),
    )
    store.upsert(run)
    wait_reg = WaitConditionRegistry()

    fake_cfg = SimpleNamespace(jobs=SimpleNamespace(durable_handlers=True))
    monkeypatch.setattr("hachi.cli.gateway_server.load_effective_config", lambda: fake_cfg)
    monkeypatch.setattr("hachi.core.runtime.store.RunStateStore", lambda: store)
    monkeypatch.setattr("hachi.core.runtime.waits.get_wait_registry", lambda: wait_reg)

    runtime = _InProcessGatewayRuntime()
    cp = _build_gateway_control_plane(runtime=runtime, support=runtime)
    try:
        assert wait_reg.get_condition("run-boot-1") is not None
    finally:
        if cp._wake_cleanup is not None:
            cp._wake_cleanup()
        store.close()


def test_runtime_run_with_session_lock_serializes_schedule_and_chat() -> None:
    """Scheduled tasks using run_with_session_lock cannot overlap an active chat turn."""
    runtime = _InProcessGatewayRuntime()
    agent = _LockCheckingAgent()
    runtime._agents["sess-sched"] = agent  # type: ignore[assignment]
    runtime._chat_locks["sess-sched"] = threading.Lock()

    with ThreadPoolExecutor(max_workers=2) as pool:
        chat_fut = pool.submit(runtime.chat, "sess-sched", "hold")
        assert agent.entered.wait(timeout=3.0)
        sched_fut = pool.submit(
            runtime.run_with_session_lock,
            "sess-sched",
            lambda: agent.chat("scheduled-task", surface="schedule"),
        )
        time.sleep(0.05)
        agent.release.set()
        assert chat_fut.result(timeout=5.0) == "reply:hold"
        assert sched_fut.result(timeout=5.0) == "reply:scheduled-task"

    assert agent.overlap_detected is False
