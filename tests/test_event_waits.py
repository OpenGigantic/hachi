"""Tests for waking durable runs that wait for events."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hachi.core.events import EventBus, RuntimeEvent, now_iso
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.core.runtime.waits import WaitConditionRegistry
from hachi.gateway import run_wakes
from hachi.jobs.queue import InMemoryJobQueue


def _waiting_run(
    run_id: str,
    session_id: str,
    pattern: str,
    *,
    detail: str = "",
) -> RunState:
    now = now_iso()
    return RunState(
        run_id=run_id,
        session_id=session_id,
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=WaitKind.EVENT, key=pattern, created_at=now),
        detail=detail,
        updated_at=now,
    )


def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *runs: RunState) -> RunStateStore:
    store = RunStateStore(db_path=tmp_path / "runs.db")
    for run in runs:
        store.upsert(run)
    monkeypatch.setattr("hachi.core.runtime.store.RunStateStore", lambda: store)
    return store


def _event(name: str, payload: dict[str, object] | None = None) -> RuntimeEvent:
    return RuntimeEvent(name=name, payload=payload or {}, timestamp=now_iso())


def test_wait_registry_keeps_every_waiter_armed_on_a_key() -> None:
    """Disarming one run must leave another run armed on the same key."""
    registry = WaitConditionRegistry()
    wait = WaitCondition(kind=WaitKind.EVENT, key="deploy.*", created_at=now_iso())
    registry.arm("run-1", wait)
    registry.arm("run-2", wait)

    registry.disarm("run-1")

    assert registry.get_condition("run-1") is None
    assert registry.get_condition("run-2") == wait
    assert registry.list_armed() == [("deploy.*", "run-2")]


def test_event_wait_bridge_wakes_every_matching_run_through_wake_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One event wakes every run armed on the pattern and keeps each session id."""
    queue = InMemoryJobQueue()
    registry = WaitConditionRegistry()
    first = _waiting_run("run-evt-1", "sess-1", "deploy.*", detail="cut off once")
    second = _waiting_run("run-evt-2", "sess-2", "deploy.*")
    other = _waiting_run("run-evt-3", "sess-3", "release.*")
    store = _store(tmp_path, monkeypatch, first, second, other)
    for run in (first, second, other):
        assert run.wait is not None
        registry.arm(run.run_id, run.wait)

    bus = EventBus()
    bridge = run_wakes.EventWaitBridge(registry, queue)
    bridge.attach(bus)
    try:
        bus.publish(_event("other.event"))
        assert queue.get_pending(limit=10) == []

        bus.publish(_event("deploy.finished", {"sha": "abc123"}))
        bus.publish(_event("deploy.finished", {"sha": "def456"}))
    finally:
        bridge.stop()
        store.close()

    jobs = queue.get_pending(limit=10)
    assert {job.session_id for job in jobs} == {"sess-1", "sess-2"}
    assert all(job.handler_name == "resume_run" for job in jobs)
    assert all(job.name.startswith("wake:") for job in jobs)
    expected = {
        "reason": "event",
        "event_name": "deploy.finished",
        "payload": {"sha": "abc123"},
    }
    for job in jobs:
        assert job.payload["result"] == expected
    by_session = {job.session_id: job for job in jobs}
    assert by_session["sess-1"].payload["retry_of"] == first.updated_at
    assert "retry_of" not in by_session["sess-2"].payload
    assert registry.get_condition("run-evt-3") == other.wait


def test_event_wait_bridge_wakes_a_run_armed_after_a_resolved_pattern(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later run on the same pattern wakes after an earlier pattern resolved."""
    queue = InMemoryJobQueue()
    registry = WaitConditionRegistry()
    first = _waiting_run("run-seq-1", "sess-seq-1", "deploy.*")
    second = _waiting_run("run-seq-2", "sess-seq-2", "deploy.*")
    store = _store(tmp_path, monkeypatch, first, second)
    bus = EventBus()
    bridge = run_wakes.EventWaitBridge(registry, queue)
    bridge.attach(bus)
    try:
        assert first.wait is not None
        registry.arm(first.run_id, first.wait)
        bus.publish(_event("deploy.done", {"sha": "first"}))
        assert [job.session_id for job in queue.get_pending(limit=10)] == ["sess-seq-1"]

        assert second.wait is not None
        registry.arm(second.run_id, second.wait)
        bus.publish(_event("deploy.done", {"sha": "second"}))
    finally:
        bridge.stop()
        store.close()

    jobs = queue.get_pending(limit=10)
    assert [job.session_id for job in jobs] == ["sess-seq-1", "sess-seq-2"]
    assert jobs[1].payload["result"]["payload"] == {"sha": "second"}


def test_event_wait_bridge_hears_events_from_a_replaced_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bus created by a later boot_agent is heard by the same bridge."""
    queue = InMemoryJobQueue()
    registry = WaitConditionRegistry()
    first_bus = EventBus()
    later_bus = EventBus()
    shared = SimpleNamespace(event_wait_bridge=None, event_bus=first_bus)

    bridge = run_wakes.start_event_wait_bridge(first_bus, registry, queue, shared=shared)
    assert bridge is not None
    assert run_wakes.start_event_wait_bridge(first_bus, registry, queue, shared=shared) is bridge
    shared.event_bus = later_bus
    assert run_wakes.start_event_wait_bridge(later_bus, registry, queue, shared=shared) is bridge
    assert first_bus.subscription_count == 1
    assert later_bus.subscription_count == 1

    run = _waiting_run("run-later", "sess-later", "deploy.*")
    store = _store(tmp_path, monkeypatch, run)
    assert run.wait is not None
    registry.arm(run.run_id, run.wait)
    try:
        later_bus.publish(_event("deploy.finished", {"sha": "later"}))
    finally:
        bridge.stop()
        store.close()

    jobs = queue.get_pending(limit=10)
    assert [job.session_id for job in jobs] == ["sess-later"]
    assert jobs[0].payload["result"]["payload"] == {"sha": "later"}


def test_gateway_boot_starts_the_event_wait_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_boot_gateway_durable_runs starts the bridge when durable handlers are enabled."""
    from hachi.cli import gateway_server

    queue = InMemoryJobQueue()
    registry = WaitConditionRegistry()
    bus = EventBus()
    shared = SimpleNamespace(event_bus=bus, event_wait_bridge=None, wait_registry=None)
    monkeypatch.setattr(
        run_wakes,
        "ProcessSharedServices",
        SimpleNamespace(instance=lambda: shared),
    )
    monkeypatch.setattr("hachi.core.runtime.waits.get_wait_registry", lambda: registry)
    fake_config = SimpleNamespace(jobs=SimpleNamespace(durable_handlers=True))
    monkeypatch.setattr(gateway_server, "load_effective_config", lambda: fake_config)
    plane = SimpleNamespace(resolve_wake_queue=lambda: queue)

    run = _waiting_run("run-boot", "sess-boot", "deploy.*")
    store = _store(tmp_path, monkeypatch, run)
    assert run.wait is not None
    registry.arm(run.run_id, run.wait)
    try:
        gateway_server._boot_gateway_durable_runs(plane, gateway_server.load_effective_config)
        assert shared.wait_registry is registry
        bus.publish(_event("deploy.finished", {"sha": "boot"}))
        jobs = queue.get_pending(limit=10)
        assert [job.session_id for job in jobs] == ["sess-boot"]
    finally:
        bridge = shared.event_wait_bridge
        if bridge is not None:
            bridge.stop()
        store.close()


def test_gateway_boot_leaves_event_bridge_off_when_durable_handlers_are_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gateway boot does not attach the bridge when durable handlers are disabled."""
    from hachi.cli import gateway_server

    queue = InMemoryJobQueue()
    bus = EventBus()
    shared = SimpleNamespace(event_bus=bus, event_wait_bridge=None, wait_registry=None)
    monkeypatch.setattr(
        run_wakes,
        "ProcessSharedServices",
        SimpleNamespace(instance=lambda: shared),
    )
    fake_config = SimpleNamespace(jobs=SimpleNamespace(durable_handlers=False))
    plane = SimpleNamespace(resolve_wake_queue=lambda: queue)

    gateway_server._boot_gateway_durable_runs(plane, lambda: fake_config)

    assert shared.event_wait_bridge is None
    assert bus.subscription_count == 0


def test_boot_agent_attaches_the_bridge_to_each_new_event_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later boot_agent replaces shared.event_bus, and the bridge hears the new bus."""
    from hachi.gateway.orchestrator import boot_agent
    from hachi.gateway.shared_services import ProcessSharedServices

    config_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"

    class _TmpDirs:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            self.user_config_path = str(config_dir)
            self.user_data_path = str(data_dir)
            self.user_cache_path = str(cache_dir)
            self.user_state_path = str(data_dir)

    monkeypatch.setenv("HACHI_DISABLE_DOTENV_AUTOLOAD", "1")
    monkeypatch.setattr("hachi.core.config._paths.PlatformDirs", _TmpDirs)
    config_dir.mkdir(parents=True)
    (config_dir / "settings.toml").write_text(
        '[jobs]\ndurable_handlers = true\n\n[memory]\nbackend = "in_memory"\n',
        encoding="utf-8",
    )
    ProcessSharedServices.clear()
    seen_buses: list[object] = []
    original = run_wakes.start_event_wait_bridge

    def spy(
        event_bus: Any,
        wait_registry: Any,
        job_queue: Any,
        shared: Any = None,
    ) -> Any:
        seen_buses.append(event_bus)
        return original(event_bus, wait_registry, job_queue, shared=shared)

    monkeypatch.setattr(run_wakes, "start_event_wait_bridge", spy)
    sessions = []
    try:
        sessions.append(boot_agent())
        first_bus = ProcessSharedServices.instance().event_bus
        sessions.append(boot_agent())
        shared = ProcessSharedServices.instance()
        second_bus = shared.event_bus
        assert first_bus is not None
        assert second_bus is not None
        assert second_bus is not first_bus
        assert seen_buses == [first_bus, second_bus]
        assert shared.event_wait_bridge is not None
    finally:
        for session in sessions:
            session.shutdown()
        ProcessSharedServices.clear()
