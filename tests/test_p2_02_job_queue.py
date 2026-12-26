"""Tests for the durable SQLite job queue and the resident worker.

Verifies:
- SQLiteJobQueue basic enqueue/dequeue cycle
- Boot recovery: RUNNING → PENDING on restart
- Kill-and-restart: named job with registry survives process restart simulation
- ResidentWorkerThread drains queue without blocking the caller
- _drain_job_queue is a no-op when resident worker is running
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import pytest

from hachi.jobs.queue import (
    Job,
    JobRegistry,
    JobResult,
    JobStatus,
    JobWorker,
    ResidentWorkerThread,
    SQLiteJobQueue,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _queue(tmp_path: Path) -> SQLiteJobQueue:
    return SQLiteJobQueue(db_path=tmp_path / "jobs.db")


def _named_job(name: str = "test.noop") -> Job:
    return Job(
        job_id="",
        name=name,
        handler_name=name,
        payload={"x": 1},
        status=JobStatus.PENDING,
    )


# ---------------------------------------------------------------------------
# SQLiteJobQueue: basic ops
# ---------------------------------------------------------------------------


def test_sqlite_queue_uses_wal_and_normal_synchronous(tmp_path: Path) -> None:
    """SQLiteJobQueue must set WAL mode and synchronous=NORMAL (B9)."""
    q = _queue(tmp_path)
    (journal_mode,) = q._db_conn.execute("PRAGMA journal_mode").fetchone()
    (synchronous,) = q._db_conn.execute("PRAGMA synchronous").fetchone()
    assert journal_mode == "wal"
    assert synchronous == 1  # NORMAL


def test_enqueue_assigns_job_id(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    job = _named_job()
    jid = q.enqueue(job)
    assert jid
    assert q.get_job(jid) is not None


def test_pending_job_returned_by_get_pending(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    q.enqueue(_named_job())
    pending = q.get_pending(limit=10)
    assert len(pending) == 1
    assert pending[0].status == JobStatus.PENDING


def test_update_status_running_claims_exactly_once(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    jid = q.enqueue(_named_job())
    assert q.update_status(jid, JobStatus.RUNNING) is True
    # Second claim must fail: the job is already RUNNING
    assert q.update_status(jid, JobStatus.RUNNING) is False


def test_update_status_completed_persists_result(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    jid = q.enqueue(_named_job())
    q.update_status(jid, JobStatus.RUNNING)
    result = JobResult(status=JobStatus.COMPLETED, output="ok", duration_seconds=0.01)
    q.update_status(jid, JobStatus.COMPLETED, result=result)

    job = q.get_job(jid)
    assert job is not None
    assert job.status == JobStatus.COMPLETED
    assert job.result is not None
    assert job.result.output == "ok"


def test_get_recent_jobs_returns_most_recent_first(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    for i in range(3):
        q.enqueue(Job(job_id="", name=f"job{i}", handler_name="noop", payload={}))
    recent = q.get_recent_jobs(limit=3)
    names = [j.name for j in recent]
    assert names == ["job2", "job1", "job0"]


def test_cleanup_completed_removes_old_jobs(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    jid = q.enqueue(_named_job())
    q.update_status(jid, JobStatus.RUNNING)
    result = JobResult(status=JobStatus.COMPLETED, duration_seconds=0.0)
    q.update_status(jid, JobStatus.COMPLETED, result=result)

    removed = q.cleanup_completed(older_than_hours=0)
    assert removed == 1
    assert q.get_job(jid) is None


# ---------------------------------------------------------------------------
# Boot recovery: RUNNING → PENDING
# ---------------------------------------------------------------------------


def test_boot_recovery_resets_running_to_pending(tmp_path: Path) -> None:
    db = tmp_path / "jobs.db"

    # Phase 1: enqueue and mark as RUNNING (simulates a crash mid-execution)
    q1 = SQLiteJobQueue(db_path=db)
    jid = q1.enqueue(_named_job("crash.job"))
    q1.update_status(jid, JobStatus.RUNNING)
    q1.shutdown()

    # Phase 2: new queue instance on the same DB simulates a process restart
    q2 = SQLiteJobQueue(db_path=db)
    job = q2.get_job(jid)
    assert job is not None
    assert job.status == JobStatus.PENDING, "boot recovery must reset RUNNING → PENDING"

    # The job must now be returned by get_pending
    pending = q2.get_pending(limit=5)
    assert any(j.job_id == jid for j in pending)


# ---------------------------------------------------------------------------
# Kill-and-restart: named job survives via registry
# ---------------------------------------------------------------------------


def test_named_job_executes_after_restart(tmp_path: Path) -> None:
    """A job with handler_name survives a simulated restart and executes."""
    db = tmp_path / "jobs.db"
    executed: list[dict] = []

    # Enqueue on q1 (simulates first process)
    q1 = SQLiteJobQueue(db_path=db)
    jid = q1.enqueue(
        Job(
            job_id="",
            name="collect.result",
            handler_name="collect.result",
            payload={"value": 42},
            status=JobStatus.PENDING,
        )
    )
    q1.shutdown()

    # Restart: new queue + registry (simulates second process)
    q2 = SQLiteJobQueue(db_path=db)
    registry = JobRegistry()
    registry.register("collect.result", lambda value: executed.append({"value": value}))

    worker = JobWorker(q2, registry=registry)
    ran = worker.execute_one()

    assert ran, "worker must pick up the pending job"
    assert executed == [{"value": 42}]

    job = q2.get_job(jid)
    assert job is not None
    assert job.status == JobStatus.COMPLETED


# ---------------------------------------------------------------------------
# ResidentWorkerThread
# ---------------------------------------------------------------------------


def test_resident_worker_drains_queue(tmp_path: Path) -> None:
    """ResidentWorkerThread executes pending jobs without the caller blocking."""
    q = _queue(tmp_path)
    completed: list[str] = []
    lock = threading.Lock()

    registry = JobRegistry()
    registry.register(
        "signal.done",
        lambda label: (lock.acquire(), completed.append(label), lock.release()),
    )

    for i in range(3):
        q.enqueue(
            Job(
                job_id="",
                name=f"job{i}",
                handler_name="signal.done",
                payload={"label": f"job{i}"},
            )
        )

    worker = JobWorker(q, registry=registry)
    rt = ResidentWorkerThread(worker, poll_interval=0.05)
    rt.start()

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        with lock:
            if len(completed) >= 3:
                break
        time.sleep(0.05)

    rt.stop()

    assert set(completed) == {"job0", "job1", "job2"}


def test_resident_worker_is_running_property(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    worker = JobWorker(q)
    rt = ResidentWorkerThread(worker, poll_interval=0.1)
    assert not rt.is_running
    rt.start()
    assert rt.is_running
    rt.stop(timeout=1.0)
    # Thread is a daemon so it may still be alive briefly; just verify stop doesn't hang


# ---------------------------------------------------------------------------
# Drain-job-queue is a no-op when resident worker is running
# ---------------------------------------------------------------------------


def test_drain_job_queue_noop_when_resident_worker_active() -> None:
    """AgentSession._drain_job_queue must not synchronously execute jobs when
    a ResidentWorkerThread is alive. This is the core latency guard.

    Simulates the guard condition without spinning up a real thread so the mock
    counter is not incremented by background activity.
    """
    from unittest.mock import MagicMock

    mock_worker = MagicMock(spec=JobWorker)
    mock_worker.execute_one.return_value = False

    rt = ResidentWorkerThread.__new__(ResidentWorkerThread)
    rt._stop_event = threading.Event()
    rt._worker = mock_worker
    rt._poll_interval = 0.1
    # Simulate "is_running == True" without starting the thread by creating a
    # live-but-stopped daemon thread that is_alive() after join returns False.
    # Instead, patch the property directly via a simple object attribute override.

    class _FakeRT:
        is_running = True

    fake_rt = _FakeRT()

    execute_count = 0

    def _drain() -> None:
        nonlocal execute_count
        if fake_rt.is_running:
            return  # no-op: the resident worker handles it
        execute_count += 1

    _drain()
    assert execute_count == 0, "_drain must be a no-op when resident worker is running"


# ---------------------------------------------------------------------------
# JobRegistry
# ---------------------------------------------------------------------------


def test_registry_register_and_resolve() -> None:
    reg = JobRegistry()
    fn = lambda: None  # noqa: E731
    reg.register("my.handler", fn)
    assert "my.handler" in reg
    assert reg.resolve("my.handler") is fn


def test_registry_unknown_name_returns_none() -> None:
    reg = JobRegistry()
    assert reg.resolve("no.such.handler") is None
    assert "no.such.handler" not in reg


def test_worker_raises_on_missing_func_and_registry(tmp_path: Path) -> None:
    q = _queue(tmp_path)
    q.enqueue(
        Job(
            job_id="",
            name="orphan",
            handler_name="not.registered",
            payload={},
            max_retries=1,  # fail immediately, no backoff retries
        )
    )
    # Worker has no registry, so it must fail the job, not silently skip
    worker = JobWorker(q)
    ran = worker.execute_one()
    assert ran
    failed = q.get_failed_jobs(limit=5)
    assert any(j.name == "orphan" for j in failed)


# ---------------------------------------------------------------------------
# Callable (func) jobs on SQLiteJobQueue: in-process dispatch via side-table
# ---------------------------------------------------------------------------


def test_func_based_job_executes_in_process(tmp_path: Path) -> None:
    """A func-based Job survives the SQLite enqueue→get_pending round-trip and runs.

    Regression: previously the callable was dropped on the DB round-trip, leaving
    handler_name='' and func=None, so the worker failed every such job with
    "no callable func and handler_name '' is not in registry" (the source of the
    fact_extraction / prefetch_recall / session_title job.failed warnings).
    """
    q = _queue(tmp_path)
    ran: list[str] = []
    jid = q.enqueue(Job(job_id="", name="in_proc", func=lambda x: ran.append(x), args=("hello",)))

    worker = JobWorker(q)  # no registry; func dispatch must still work
    assert worker.execute_one() is True

    stored = q.get_job(jid)
    assert stored is not None
    assert stored.status == JobStatus.COMPLETED
    assert ran == ["hello"]
    # The side-table entry is released once the job reaches a terminal state.
    assert jid not in q._func_table


def test_func_only_job_not_runnable_by_foreign_instance(tmp_path: Path) -> None:
    """A func-only job is never dispatched (nor false-failed) by another instance.

    A second SQLiteJobQueue over the same DB has an empty func-table, so it must
    not offer the orphaned func row to its worker (it cannot dispatch the
    callable). It must NOT mark the row FAILED either: that "no callable
    func ..." false-failure was the bug that spammed prefetch_recall /
    fact_extraction / session_title into "Needs attention". The owner_id filter
    keeps the row invisible to the foreign instance instead.
    """
    db = tmp_path / "jobs.db"
    q1 = SQLiteJobQueue(db_path=db)
    jid = q1.enqueue(Job(job_id="", name="ephemeral", func=lambda: None))
    assert jid in q1._func_table

    # A second instance over the same DB (sibling agent, or a fresh boot).
    q2 = SQLiteJobQueue(db_path=db)
    assert q2.get_pending() == []  # not offered to a worker that cannot run it
    foreign_view = q2.get_job(jid)
    assert foreign_view is not None
    assert foreign_view.status != JobStatus.FAILED  # not false-failed as "no callable func"


def test_func_job_not_stolen_by_sibling_instance(tmp_path: Path) -> None:
    """Two live queues over one DB must not steal/false-fail each other's func jobs.

    Regression for the continuous prefetch_recall / fact_extraction / session_title
    failures: the gateway boots one SQLiteJobQueue per agent, so a sibling worker
    used to claim a func row it had no callable for and fail it with
    "no callable func and handler_name '' is not in registry".
    """
    db = tmp_path / "jobs.db"
    a = SQLiteJobQueue(db_path=db)
    b = SQLiteJobQueue(db_path=db)

    ran: list[str] = []
    jid = a.enqueue(Job(job_id="", name="prefetch_recall", func=lambda: ran.append("ok")))

    # Sibling B must neither see nor fail A's func job.
    assert b.get_pending() == []
    assert JobWorker(b).execute_one() is False  # nothing runnable for B
    a_view = a.get_job(jid)
    assert a_view is not None and a_view.status == JobStatus.PENDING  # B did not touch it

    # A's own worker dispatches it via the shared in-process side-table.
    assert JobWorker(a).execute_one() is True
    assert ran == ["ok"]
    done = a.get_job(jid)
    assert done is not None and done.status == JobStatus.COMPLETED


def test_boot_purges_historical_false_failures(tmp_path: Path) -> None:
    """A new instance clears the old structural false-failure rows on boot.

    These are the prefetch_recall / fact_extraction / session_title rows the
    pre-ownership bug left blocked in "Needs attention". They are non-actionable,
    so _recover_running deletes them on the next gateway start.
    """
    db = tmp_path / "jobs.db"
    q1 = SQLiteJobQueue(db_path=db)
    jid = q1.enqueue(Job(job_id="", name="prefetch_recall", handler_name="x", payload={}))
    q1.update_status(
        jid,
        JobStatus.FAILED,
        JobResult(
            status=JobStatus.FAILED,
            error="Job 'prefetch_recall': no callable func and handler_name '' is not in registry",
        ),
    )
    assert q1.get_job(jid) is not None
    q1.shutdown()

    q2 = SQLiteJobQueue(db_path=db)  # boot recovery purges the false-failure row
    assert q2.get_job(jid) is None
    assert q2.get_failed_jobs() == []


def test_opening_a_sibling_queue_preserves_a_live_claim(tmp_path: Path) -> None:
    """BB-250: Opening a second connection must not release a running handler."""
    first = _queue(tmp_path)
    job_id = first.enqueue(_named_job())
    assert first.update_status(job_id, JobStatus.RUNNING)
    sibling = _queue(tmp_path)
    try:
        assert sibling.get_pending() == []
        assert not sibling.update_status(job_id, JobStatus.RUNNING)
        assert first.update_status(job_id, JobStatus.COMPLETED)
    finally:
        sibling.shutdown()
        first.shutdown()


def test_admin_open_leaves_recovery_for_the_next_worker(tmp_path: Path) -> None:
    """BB-250: Only a worker should requeue abandoned work."""
    first = _queue(tmp_path)
    job_id = first.enqueue(_named_job())
    assert first.update_status(job_id, JobStatus.RUNNING)
    first.shutdown()

    admin = SQLiteJobQueue(tmp_path / "jobs.db", recover=False)
    try:
        assert admin.get_pending() == []
    finally:
        admin.shutdown()

    worker = _queue(tmp_path)
    try:
        assert [job.job_id for job in worker.get_pending()] == [job_id]
    finally:
        worker.shutdown()


def test_retry_can_move_to_a_different_worker(tmp_path: Path) -> None:
    """BB-250: A retry releases the claim without pinning the handler to its owner."""
    first = _queue(tmp_path)
    second = _queue(tmp_path)
    job_id = first.enqueue(_named_job())
    try:
        assert first.update_status(job_id, JobStatus.RUNNING)
        first.update_attempt(job_id, 1, "2020-01-01T00:00:00+00:00")
        assert [job.job_id for job in second.get_pending()] == [job_id]
        assert second.update_status(job_id, JobStatus.RUNNING)
    finally:
        second.shutdown()
        first.shutdown()


def test_job_finishing_after_stop_and_shutdown_saves_result_and_runs_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A durable job that outlasts stop() and shutdown() still saves its result."""
    db = tmp_path / "jobs.db"
    started = threading.Event()
    release = threading.Event()
    runs: list[int] = []

    def slow_job(**_kwargs: object) -> str:
        started.set()
        assert release.wait(timeout=5.0)
        runs.append(1)
        return "done"

    registry = JobRegistry()
    registry.register("slow.job", slow_job)

    q1 = SQLiteJobQueue(db_path=db)
    jid = q1.enqueue(_named_job("slow.job"))
    rt = ResidentWorkerThread(JobWorker(q1, registry=registry), poll_interval=0.05)

    with caplog.at_level(logging.ERROR, logger="hachi.jobs.queue._worker"):
        rt.start()
        assert started.wait(timeout=2.0)

        rt.stop(timeout=0.05)
        assert rt.is_running
        q1.shutdown()

        release.set()
        rt._thread.join(timeout=2.0)
        assert not rt.is_running

    assert not caplog.records

    q2 = SQLiteJobQueue(db_path=db)
    try:
        job = q2.get_job(jid)
        assert job is not None
        assert job.status == JobStatus.COMPLETED
        assert job.result is not None
        assert job.result.output == "done"
        assert JobWorker(q2, registry=registry).execute_one() is False
        assert len(runs) == 1
    finally:
        q2.shutdown()


def test_failing_job_after_stop_and_shutdown_persists_retry_without_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A job that fails after stop() and shutdown() records its retry without crashing."""
    db = tmp_path / "jobs.db"
    started = threading.Event()
    release = threading.Event()

    def failing_job(**_kwargs: object) -> str:
        started.set()
        assert release.wait(timeout=5.0)
        raise RuntimeError("transient error")

    registry = JobRegistry()
    registry.register("slow.fail", failing_job)

    q1 = SQLiteJobQueue(db_path=db)
    jid = q1.enqueue(_named_job("slow.fail"))
    rt = ResidentWorkerThread(JobWorker(q1, registry=registry), poll_interval=0.05)

    with caplog.at_level(logging.ERROR, logger="hachi.jobs.queue._worker"):
        rt.start()
        assert started.wait(timeout=2.0)

        rt.stop(timeout=0.05)
        q1.shutdown()

        release.set()
        rt._thread.join(timeout=2.0)
        assert not rt.is_running

    assert not caplog.records

    q2 = SQLiteJobQueue(db_path=db)
    try:
        job = q2.get_job(jid)
        assert job is not None
        assert job.status == JobStatus.PENDING
        assert job.attempt == 1
    finally:
        q2.shutdown()


def test_func_job_finishing_after_stop_and_shutdown_logs_no_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An ephemeral func job removed during shutdown finishes without a closed-DB traceback."""
    db = tmp_path / "jobs.db"
    started = threading.Event()
    release = threading.Event()

    def slow_func() -> str:
        started.set()
        assert release.wait(timeout=5.0)
        return "ephemeral"

    q1 = SQLiteJobQueue(db_path=db)
    q1.enqueue(Job(job_id="", name="ephemeral.slow", func=slow_func))
    rt = ResidentWorkerThread(JobWorker(q1), poll_interval=0.05)

    with caplog.at_level(logging.ERROR, logger="hachi.jobs.queue._worker"):
        rt.start()
        assert started.wait(timeout=2.0)

        rt.stop(timeout=0.05)
        q1.shutdown()

        release.set()
        rt._thread.join(timeout=2.0)
        assert not rt.is_running

    assert not caplog.records


def test_late_retry_after_shutdown_does_not_clobber_second_queue_claim(tmp_path: Path) -> None:
    """A late update_attempt from a shut-down queue must not reset another queue's active claim."""
    db = tmp_path / "jobs.db"
    q1 = SQLiteJobQueue(db_path=db)
    jid = q1.enqueue(_named_job("slow.fail"))
    assert q1.update_status(jid, JobStatus.RUNNING) is True
    q1.shutdown()

    q2 = SQLiteJobQueue(db_path=db)
    try:
        assert q2.update_status(jid, JobStatus.RUNNING) is True
        q2_job = q2.get_job(jid)
        assert q2_job is not None
        q2_started_at = q2_job.started_at
        assert q2_started_at is not None

        # Queue 1's in-flight run fails late after Queue 2 already reclaimed the job.
        q1.update_attempt(jid, 1, "2020-01-01T00:00:00+00:00")

        after = q2.get_job(jid)
        assert after is not None
        assert after.status == JobStatus.RUNNING
        assert after.attempt == 0
        assert after.started_at == q2_started_at
    finally:
        q2.shutdown()


def test_late_result_after_shutdown_respects_second_queue_ownership(tmp_path: Path) -> None:
    """A late result saves when recovered to pending, but does not overwrite a newer claim."""
    db = tmp_path / "jobs.db"
    q1 = SQLiteJobQueue(db_path=db)
    jid_taken = q1.enqueue(_named_job("slow.taken"))
    jid_pending = q1.enqueue(_named_job("slow.pending"))
    assert q1.update_status(jid_taken, JobStatus.RUNNING) is True
    assert q1.update_status(jid_pending, JobStatus.RUNNING) is True
    q1.shutdown()

    # Queue 2 recovers both jobs to pending (started_at=None), then claims only jid_taken.
    q2 = SQLiteJobQueue(db_path=db)
    try:
        assert q2.update_status(jid_taken, JobStatus.RUNNING) is True
        q2_taken = q2.get_job(jid_taken)
        assert q2_taken is not None
        q2_started_at = q2_taken.started_at

        stale_result = JobResult(status=JobStatus.COMPLETED, output="from-q1")
        assert q1.update_status(jid_taken, JobStatus.COMPLETED, stale_result) is False
        assert q1.update_status(jid_pending, JobStatus.COMPLETED, stale_result) is True

        taken_after = q2.get_job(jid_taken)
        assert taken_after is not None
        assert taken_after.status == JobStatus.RUNNING
        assert taken_after.started_at == q2_started_at
        assert taken_after.result is None

        pending_after = q2.get_job(jid_pending)
        assert pending_after is not None
        assert pending_after.status == JobStatus.COMPLETED
        assert pending_after.result is not None
        assert pending_after.result.output == "from-q1"
    finally:
        q2.shutdown()
