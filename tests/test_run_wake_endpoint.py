"""Tests for POST /runs/{run_id}/wake, which resumes a WAITING durable run."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hachi.core.events import now_iso
from hachi.core.runtime.job_handlers import handle_resume_run
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.core.runtime.waits import WaitConditionRegistry
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.gateway.shared_services import ProcessSharedServices
from hachi.jobs.queue import InMemoryJobQueue, JobRegistry, JobStatus, JobWorker, SQLiteJobQueue


def test_wake_resumes_the_run_without_a_job_queue_detour(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-134: the endpoint tried a job queue that doesn't exist on every wake."""
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    RunStateStore().upsert(
        RunState(
            run_id="run-1",
            session_id="session-1",
            status=RunStatus.WAITING,
            wait=WaitCondition(kind=WaitKind.USER, key="run-1", created_at=now_iso()),
            resume_cursor=1,
            payload={},
            updated_at=now_iso(),
        )
    )
    resumed: list[tuple[str, dict[str, Any]]] = []
    # resume_run boots a full agent session, so the test records the call instead.
    monkeypatch.setattr(
        "hachi.core.runtime.resume.resume_run",
        lambda run_id, payload: resumed.append((run_id, payload)),
    )
    client = TestClient(create_gateway_app(GatewayControlPlane(), auth_token=None))

    with caplog.at_level(logging.WARNING):
        response = client.post("/runs/run-1/wake", json={"result": {"approved": True}})

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "waking", "run_id": "run-1", "source": "webhook"}
    assert resumed == [("run-1", {"approved": True})]
    assert "failed to enqueue" not in caplog.text


def _seed_waiting_run(run_id: str = "run-1", session_id: str = "session-1") -> None:
    RunStateStore().upsert(
        RunState(
            run_id=run_id,
            session_id=session_id,
            status=RunStatus.WAITING,
            wait=WaitCondition(kind=WaitKind.USER, key=run_id, created_at=now_iso()),
            resume_cursor=1,
            payload={},
            updated_at=now_iso(),
        )
    )


def test_wake_enqueues_resume_job_when_job_queue_is_wired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /runs/{run_id}/wake enqueues a durable resume_run job instead of running inline."""
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    _seed_waiting_run()
    inline_calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "hachi.core.runtime.resume.resume_run",
        lambda run_id, payload: inline_calls.append((run_id, payload)),
    )

    queue = InMemoryJobQueue()
    cp = GatewayControlPlane()
    cp.job_queue = queue
    client = TestClient(create_gateway_app(cp, auth_token=None))

    response = client.post("/runs/run-1/wake", json={"result": {"approved": True}})

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "waking", "run_id": "run-1", "source": "webhook"}
    assert inline_calls == []
    pending = queue.get_pending()
    assert len(pending) == 1
    assert pending[0].handler_name == "resume_run"
    assert pending[0].payload == {"run_id": "run-1", "result": {"approved": True}}
    assert pending[0].session_id == "session-1"
    assert pending[0].status == JobStatus.PENDING


def test_wake_uses_process_shared_services_job_queue(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When ProcessSharedServices owns a JobQueue, bare GatewayControlPlane uses it."""
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    _seed_waiting_run(run_id="run-shared", session_id="session-shared")
    queue = SQLiteJobQueue(db_path=tmp_path / "jobs.db")
    shared = ProcessSharedServices(
        skill_engine=None,
        mcp_manager=None,
        graph_index=None,
        memory_writer=None,
        brain_dir=str(tmp_path),
        job_queue=queue,
    )
    monkeypatch.setattr(ProcessSharedServices, "instance", classmethod(lambda cls: shared))

    try:
        client = TestClient(create_gateway_app(GatewayControlPlane(), auth_token=None))
        response = client.post("/runs/run-shared/wake", json={"result": {"ok": True}})

        assert response.status_code == 200, response.text
        pending = queue.get_pending()
        assert len(pending) == 1
        assert pending[0].handler_name == "resume_run"
        assert pending[0].payload == {"run_id": "run-shared", "result": {"ok": True}}
    finally:
        queue.shutdown()


def test_wake_disarms_only_the_requested_run_on_a_shared_wait_key(
    monkeypatch: pytest.MonkeyPatch, isolated_hachi_home: Path
) -> None:
    """Waking one of two runs on one event pattern leaves the other run armed."""
    del isolated_hachi_home
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    registry = WaitConditionRegistry()
    monkeypatch.setattr("hachi.core.runtime.waits.get_wait_registry", lambda: registry)
    now = now_iso()
    wait = WaitCondition(kind=WaitKind.EVENT, key="deploy.*", created_at=now)
    first = RunState(
        run_id="run-one",
        session_id="session-one",
        status=RunStatus.WAITING,
        wait=wait,
        resume_cursor=1,
        payload={},
        updated_at=now,
    )
    second = RunState(
        run_id="run-two",
        session_id="session-two",
        status=RunStatus.WAITING,
        wait=wait,
        resume_cursor=1,
        payload={},
        updated_at=now,
    )
    store = RunStateStore()
    try:
        for run in (first, second):
            store.upsert(run)
            registry.arm(run.run_id, wait)
    finally:
        store.close()

    queue = InMemoryJobQueue()
    cp = GatewayControlPlane()
    cp.job_queue = queue
    client = TestClient(create_gateway_app(cp, auth_token=None))

    response = client.post("/runs/run-one/wake", json={"result": {"ok": True}})

    assert response.status_code == 200, response.text
    assert registry.get_condition("run-one") is None
    assert registry.get_condition("run-two") == wait
    assert registry.list_armed() == [("deploy.*", "run-two")]
    pending = queue.get_pending()
    assert [job.payload["run_id"] for job in pending] == ["run-one"]
    assert registry.resolve_all("deploy.*", {"ok": True}) == ["run-two"]


def test_wake_job_survives_restart_and_runs_handler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A wake enqueued to SQLiteJobQueue survives a queue restart and runs handle_resume_run."""
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    _seed_waiting_run(run_id="run-restart", session_id="session-restart")
    db_path = tmp_path / "jobs.db"

    queue_before = SQLiteJobQueue(db_path=db_path)
    cp = GatewayControlPlane()
    cp.job_queue = queue_before
    client = TestClient(create_gateway_app(cp, auth_token=None))
    response = client.post("/runs/run-restart/wake", json={"result": {"step": "go"}})
    assert response.status_code == 200
    queue_before.shutdown()

    resumed: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "hachi.core.runtime.resume.resume_run",
        lambda run_id, payload: resumed.append((run_id, payload)) or "done",
    )

    queue_after = SQLiteJobQueue(db_path=db_path)
    try:
        registry = JobRegistry()
        registry.register("resume_run", handle_resume_run)
        worker = JobWorker(queue_after, registry=registry)
        assert worker.execute_one() is True
        assert resumed == [("run-restart", {"step": "go"})]
    finally:
        queue_after.shutdown()
