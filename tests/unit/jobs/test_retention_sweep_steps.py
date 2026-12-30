"""The resident worker's retention sweep, run through the thread against real stores.

Each step prunes its own store with its own TTL from ``RetentionSettings``, and a
step that fails is logged without stopping the steps after it (BB-72).
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from hachi.core.config import RetentionSettings
from hachi.core.sessions import SessionStore
from hachi.core.storage import CheckpointManager
from hachi.jobs.queue import JobRegistry, JobWorker, ResidentWorkerThread, SQLiteJobQueue

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

# Distinct TTLs, so a step handed another step's TTL keeps a row it should prune.
RETENTION = RetentionSettings(
    sweep_interval_seconds=0.05,
    jobs_retention_hours=2,
    idempotency_key_retention_hours=5,
    interaction_log_retention_days=2,
    daily_spend_retention_days=6,
    checkpoint_retention_days=4,
)


def _ago(**delta: float) -> datetime:
    return datetime.now(UTC) - timedelta(**delta)


def _seed_job(queue: SQLiteJobQueue, job_id: str, completed: datetime) -> None:
    stamp = completed.isoformat()
    with queue._conn() as conn:
        conn.execute(
            "INSERT INTO jobs (job_id, name, handler_name, payload, status, created_at,"
            " completed_at) VALUES (?, ?, 'noop', '{}', 'completed', ?, ?)",
            (job_id, job_id, stamp, stamp),
        )


def _seed_store(store: SessionStore) -> None:
    session_id = store.start_session()
    rows = [
        (
            "INSERT INTO idempotency_keys (session_id, idem_key, response_json, created_at)"
            " VALUES (?, ?, '{}', ?)",
            [
                (session_id, "key-old", _ago(hours=4).timestamp() - 2 * 3600),
                (session_id, "key-new", _ago(hours=4).timestamp()),
            ],
        ),
        (
            "INSERT INTO interaction_log (id, session_id, ts, user_input, agent_output)"
            " VALUES (?, ?, ?, 'in', 'out')",
            [
                ("log-old", session_id, _ago(days=3).isoformat()),
                ("log-new", session_id, _ago(days=1).isoformat()),
            ],
        ),
        (
            "INSERT INTO daily_spend (date, total_cost_usd, updated_at) VALUES (?, 1.0, ?)",
            [
                ((date.today() - timedelta(days=8)).isoformat(), time.time()),
                ((date.today() - timedelta(days=3)).isoformat(), time.time()),
            ],
        ),
    ]
    with store._lock:
        for sql, values in rows:
            store._conn.executemany(sql, values)
        store._conn.commit()


def _seed_checkpoints(manager: CheckpointManager, tmp_path: Path) -> tuple[str, str]:
    ids = []
    for name in ("old.txt", "new.txt"):
        target = tmp_path / name
        target.write_text(name, encoding="utf-8")
        snap_id = manager.snapshot(target, label=name)
        assert snap_id is not None
        ids.append(snap_id)
    index = manager._load_index()
    for entry in index:
        entry["ts"] = _ago(days=5 if entry["id"] == ids[0] else 3).isoformat()
    manager._save_index(index)
    return ids[0], ids[1]


def _run_until(thread: ResidentWorkerThread, done: Callable[[], bool]) -> None:
    thread.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not done():
            time.sleep(0.05)
    finally:
        thread.stop()


def _store_keys(store: SessionStore) -> dict[str, set[str]]:
    with store._lock:
        return {
            "keys": {r[0] for r in store._conn.execute("SELECT idem_key FROM idempotency_keys")},
            "logs": {r[0] for r in store._conn.execute("SELECT id FROM interaction_log")},
            "spend": {r[0] for r in store._conn.execute("SELECT date FROM daily_spend")},
        }


def test_sweep_prunes_every_store_with_its_own_ttl(tmp_path: Path) -> None:
    queue = SQLiteJobQueue(db_path=tmp_path / "jobs.db")
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    checkpoints = CheckpointManager(base_dir=tmp_path / "checkpoints")
    _seed_job(queue, "job-old", _ago(hours=3))
    _seed_job(queue, "job-new", _ago(hours=1))
    _seed_store(store)
    _old_snap, new_snap = _seed_checkpoints(checkpoints, tmp_path)

    thread = ResidentWorkerThread(
        JobWorker(queue, registry=JobRegistry()),
        poll_interval=0.02,
        session_store=store,
        checkpoint_manager=checkpoints,
        retention=RETENTION,
    )
    try:
        # Checkpoints are the last step, so one pruned means a whole sweep ran.
        _run_until(thread, lambda: len(checkpoints._load_index()) == 1)
        assert {j.job_id for j in queue.get_recent_jobs()} == {"job-new"}
        assert _store_keys(store) == {
            "keys": {"key-new"},
            "logs": {"log-new"},
            "spend": {(date.today() - timedelta(days=3)).isoformat()},
        }
        assert {e["id"] for e in checkpoints._load_index()} == {new_snap}
    finally:
        queue.shutdown()
        store.shutdown()


def test_a_failing_step_does_not_stop_the_steps_after_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    queue = SQLiteJobQueue(db_path=tmp_path / "jobs.db")
    closed_store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    closed_store.shutdown()
    checkpoints = CheckpointManager(base_dir=tmp_path / "checkpoints")
    _old_snap, new_snap = _seed_checkpoints(checkpoints, tmp_path)

    thread = ResidentWorkerThread(
        JobWorker(queue, registry=JobRegistry()),
        poll_interval=0.02,
        session_store=closed_store,
        checkpoint_manager=checkpoints,
        retention=RETENTION,
    )
    try:
        with caplog.at_level(logging.INFO, logger="hachi.jobs.queue"):
            _run_until(thread, lambda: len(checkpoints._load_index()) == 1)
        assert {e["id"] for e in checkpoints._load_index()} == {new_snap}
        errors = {r.getMessage() for r in caplog.records if r.levelno == logging.ERROR}
        assert {
            "RetentionSweep: error cleaning up idempotency keys",
            "RetentionSweep: error cleaning up interaction log",
            "RetentionSweep: error cleaning up daily spend",
        } <= errors
        assert all(r.exc_info for r in caplog.records if r.levelno == logging.ERROR)
        assert "RetentionSweep: pruned 1 old checkpoint(s)" in {
            r.getMessage() for r in caplog.records
        }
    finally:
        queue.shutdown()


def test_checkpoint_wal_stores_truncates_both_wal_files(tmp_path: Path) -> None:
    """The sweep checkpoints jobs.db and sessions.db WAL files to zero bytes."""
    queue = SQLiteJobQueue(db_path=tmp_path / "jobs.db")
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    _seed_job(queue, "job-new", _ago(hours=1))
    _seed_store(store)
    jobs_wal = tmp_path / "jobs.db-wal"
    sessions_wal = tmp_path / "sessions.db-wal"
    assert jobs_wal.exists() and jobs_wal.stat().st_size > 0
    assert sessions_wal.exists() and sessions_wal.stat().st_size > 0
    thread = ResidentWorkerThread(
        JobWorker(queue, registry=JobRegistry()),
        session_store=store,
    )
    try:
        thread._checkpoint_wal_stores()
        assert not jobs_wal.exists() or jobs_wal.stat().st_size == 0
        assert not sessions_wal.exists() or sessions_wal.stat().st_size == 0
    finally:
        queue.shutdown()
        store.shutdown()


def test_retention_defaults_are_the_sweep_defaults() -> None:
    """``ResidentWorkerThread`` without ``retention`` sweeps with these TTLs."""
    assert RetentionSettings().model_dump() == {
        "jobs_retention_hours": 24,
        "interaction_log_retention_days": 90,
        "idempotency_key_retention_hours": 48,
        "daily_spend_retention_days": 365,
        "checkpoint_retention_days": 30,
        "sweep_interval_seconds": 3600.0,
    }
