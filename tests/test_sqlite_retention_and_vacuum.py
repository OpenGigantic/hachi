"""Regression tests for Wave 2 PR 6: SQLite retention pruning, WAL checkpoint, and vacuum."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import HachiPaths
from hachi.core.runtime.state import RunState, RunStatus
from hachi.core.runtime.store import RunStateStore
from hachi.core.sessions import SessionStore
from hachi.core.storage import (
    FileMeta,
    FileMetaStore,
    MaintenancePolicy,
    checkpoint_and_compact_sqlite,
    prune_dead_letter_jobs,
    prune_files_and_orphan_blobs,
    prune_old_sessions,
    prune_terminal_runs,
    run_storage_maintenance,
)
from hachi.jobs.queue import Job, JobStatus, SQLiteJobQueue

if TYPE_CHECKING:
    from pathlib import Path


def _iso_days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _make_paths(tmp_path: Path) -> HachiPaths:
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for d in (paths.config_dir, paths.data_dir, paths.cache_dir, paths.state_dir):
        d.mkdir(parents=True, exist_ok=True)
    return paths


def test_prune_old_sessions_removes_expired_sessions_and_messages(tmp_path: Path) -> None:
    """prune_old_sessions removes old sessions and their messages while keeping recent ones."""
    db_path = tmp_path / "sessions.db"
    store = SessionStore(db_path=str(db_path))
    try:
        old_id = store.start_session(model="m")
        store.log_message(old_id, "user", "old prompt")
        recent_id = store.start_session(model="m")
        store.log_message(recent_id, "user", "recent prompt")
        store.flush_sync()
        with store._lock, store._conn:
            store._conn.execute(
                "UPDATE sessions SET started_at = ? WHERE id = ?",
                (_iso_days_ago(120), old_id),
            )
    finally:
        store.shutdown()

    removed = prune_old_sessions(db_path, older_than_days=90)
    assert removed == 1

    conn = sqlite3.connect(str(db_path))
    try:
        session_ids = {r[0] for r in conn.execute("SELECT id FROM sessions").fetchall()}
        msg_sids = {r[0] for r in conn.execute("SELECT session_id FROM messages").fetchall()}
    finally:
        conn.close()
    assert session_ids == {recent_id}
    assert msg_sids == {recent_id}


def test_prune_terminal_runs_preserves_waiting_and_running_runs(tmp_path: Path) -> None:
    """prune_terminal_runs removes old terminal runs but never deletes waiting or running runs."""
    db_path = tmp_path / "runs.db"
    store = RunStateStore(db_path=db_path)
    try:
        old_ts = _iso_days_ago(60)
        new_ts = _iso_days_ago(2)
        store.upsert(
            RunState(
                run_id="run-old-done",
                session_id="s1",
                status=RunStatus.COMPLETED,
                created_at=old_ts,
                updated_at=old_ts,
            )
        )
        store.upsert(
            RunState(
                run_id="run-old-waiting",
                session_id="s2",
                status=RunStatus.WAITING,
                created_at=old_ts,
                updated_at=old_ts,
            )
        )
        store.upsert(
            RunState(
                run_id="run-recent-done",
                session_id="s3",
                status=RunStatus.COMPLETED,
                created_at=new_ts,
                updated_at=new_ts,
            )
        )
    finally:
        store.close()

    removed = prune_terminal_runs(db_path, older_than_days=30)
    assert removed == 1

    verify = RunStateStore(db_path=db_path)
    try:
        assert verify.get("run-old-done") is None
        assert verify.get("run-old-waiting") is not None
        assert verify.get("run-recent-done") is not None
    finally:
        verify.close()


def test_prune_dead_letter_jobs_removes_expired_dead_letters_only(tmp_path: Path) -> None:
    """prune_dead_letter_jobs prunes expired dead-letter jobs without touching pending ones."""
    db_path = tmp_path / "jobs.db"
    q = SQLiteJobQueue(db_path=db_path, recover=False)
    try:
        old_dl = Job(job_id="dl-old", name="old", handler_name="h", status=JobStatus.DEAD_LETTER)
        new_dl = Job(job_id="dl-new", name="new", handler_name="h", status=JobStatus.DEAD_LETTER)
        pending = Job(job_id="p-1", name="pend", handler_name="h", status=JobStatus.PENDING)
        for job in (old_dl, new_dl, pending):
            q.enqueue(job)
        with q._conn() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'dead_letter', completed_at = ?, created_at = ? "
                "WHERE job_id = 'dl-old'",
                (_iso_days_ago(30), _iso_days_ago(30)),
            )
            conn.execute(
                "UPDATE jobs SET status = 'dead_letter', completed_at = ?, created_at = ? "
                "WHERE job_id = 'dl-new'",
                (_iso_days_ago(1), _iso_days_ago(1)),
            )
    finally:
        q.shutdown()

    removed = prune_dead_letter_jobs(db_path, older_than_days=14)
    assert removed == 1

    conn = sqlite3.connect(str(db_path))
    try:
        ids = {r[0] for r in conn.execute("SELECT job_id FROM jobs").fetchall()}
    finally:
        conn.close()
    assert ids == {"dl-new", "p-1"}


def test_prune_files_and_orphan_blobs_cleans_expired_rows_and_unreferenced_blobs(
    tmp_path: Path,
) -> None:
    """Expired file rows lose their blobs and sidecars, and orphan blobs on disk are removed."""
    files_db = tmp_path / "files.db"
    blobs_dir = tmp_path / "blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)

    meta_store = FileMetaStore(files_db)
    meta_store.save(
        FileMeta(
            file_id="old-file",
            name="old.txt",
            media_type="text/plain",
            size=5,
            status="extracted",
            created_at=_iso_days_ago(120),
            extracted_text_ref="old-file.extracted.txt",
        )
    )
    meta_store.save(
        FileMeta(
            file_id="fresh-file",
            name="fresh.txt",
            media_type="text/plain",
            size=5,
            status="stored",
            created_at=_iso_days_ago(2),
        )
    )
    (blobs_dir / "old-file").write_bytes(b"hello")
    (blobs_dir / "old-file.extracted.txt").write_bytes(b"hello")
    (blobs_dir / "fresh-file").write_bytes(b"world")
    (blobs_dir / "orphan-blob").write_bytes(b"stray")

    files_pruned, orphans_removed = prune_files_and_orphan_blobs(
        files_db, blobs_dir, older_than_days=90
    )
    assert files_pruned == 1
    assert orphans_removed == 1
    assert not (blobs_dir / "old-file").exists()
    assert not (blobs_dir / "old-file.extracted.txt").exists()
    assert not (blobs_dir / "orphan-blob").exists()
    assert (blobs_dir / "fresh-file").exists()
    assert meta_store.get("old-file") is None
    assert meta_store.get("fresh-file") is not None


def test_checkpoint_and_compact_sqlite_reclaims_wal_and_deleted_space(tmp_path: Path) -> None:
    """checkpoint_and_compact_sqlite truncates WAL frames and vacuums freed pages."""
    db_path = tmp_path / "bloated.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, body TEXT)")
        payload = "x" * 10_000
        conn.executemany("INSERT INTO items (body) VALUES (?)", [(payload,) for _ in range(40)])
        conn.commit()
        conn.execute("DELETE FROM items")
        conn.commit()
    finally:
        conn.close()

    before_size = db_path.stat().st_size + (
        (tmp_path / "bloated.db-wal").stat().st_size
        if (tmp_path / "bloated.db-wal").exists()
        else 0
    )
    reclaimed = checkpoint_and_compact_sqlite(db_path, checkpoint_wal=True, vacuum=True)
    after_size = db_path.stat().st_size + (
        (tmp_path / "bloated.db-wal").stat().st_size
        if (tmp_path / "bloated.db-wal").exists()
        else 0
    )
    assert reclaimed > 0
    assert after_size < before_size


def test_maintain_cli_runs_storage_maintenance_with_yes(tmp_path: Path) -> None:
    """`hachi maintain --yes` prunes expired data and reports reclaimed space."""
    paths = _make_paths(tmp_path)
    store = SessionStore(db_path=str(paths.sessions_db))
    try:
        sid = store.start_session(model="m")
        store.log_message(sid, "user", "ancient")
        store.flush_sync()
        with store._lock, store._conn:
            store._conn.execute(
                "UPDATE sessions SET started_at = ? WHERE id = ?",
                (_iso_days_ago(120), sid),
            )
    finally:
        store.shutdown()

    report = run_storage_maintenance(
        paths, MaintenancePolicy(sessions_retention_days=90, vacuum=True)
    )
    assert report.sessions_pruned == 1
    assert "sessions.db" in report.databases_compacted

    cli = CliRunner()
    with patch("hachi.cli.commands.maintenance.get_hachi_paths", return_value=paths):
        res = cli.invoke(app, ["maintain", "--yes"])
    assert res.exit_code == 0, res.output
    assert "sessions.db" in res.output
