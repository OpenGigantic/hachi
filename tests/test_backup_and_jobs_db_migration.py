"""Regression tests for full SQLite/asset backup-restore and unified jobs.db path (BB-1459)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from typing import TYPE_CHECKING
from unittest.mock import patch

from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import HachiPaths, get_hachi_paths
from hachi.jobs.queue import Job, SQLiteJobQueue
from hachi.jobs.queue._migration import migrate_legacy_jobs_db
from hachi.jobs.queue._sqlite import _default_db_path

if TYPE_CHECKING:
    from pathlib import Path


def test_jobs_db_default_path_matches_hachi_paths() -> None:
    """SQLiteJobQueue default path must resolve through HachiPaths.jobs_db."""
    paths = get_hachi_paths()
    assert paths.jobs_db == paths.state_dir / "jobs.db"
    assert paths.runs_db == paths.data_dir / "runs.db"
    assert _default_db_path() == paths.jobs_db


def test_migrate_legacy_jobs_db_moves_existing_wal_database(tmp_path: Path) -> None:
    """An existing legacy PlatformDirs jobs.db must move to HachiPaths.jobs_db with data intact."""
    legacy_dir = tmp_path / "LocalAppData" / "opengigantic" / "hachi"
    legacy_dir.mkdir(parents=True)
    legacy_db = legacy_dir / "jobs.db"

    q_old = SQLiteJobQueue(db_path=legacy_db, recover=False)
    try:
        job_id = q_old.enqueue(
            Job(job_id="", name="legacy-job", handler_name="noop", payload={"k": "v"})
        )
    finally:
        q_old.shutdown()

    target_db = tmp_path / "LocalAppData" / "hachi" / "jobs.db"
    migrated = migrate_legacy_jobs_db(target_db, (legacy_db,))
    assert migrated == legacy_db
    assert target_db.exists()
    assert not legacy_db.exists()

    q_new = SQLiteJobQueue(db_path=target_db, recover=False)
    try:
        restored = q_new.get_job(job_id)
        assert restored is not None
        assert restored.name == "legacy-job"
        assert restored.payload == {"k": "v"}
    finally:
        q_new.shutdown()


def test_migrate_legacy_jobs_db_does_not_overwrite_existing_target(tmp_path: Path) -> None:
    """Migration must leave an existing unified jobs.db untouched."""
    legacy_db = tmp_path / "legacy" / "jobs.db"
    target_db = tmp_path / "state" / "jobs.db"
    legacy_db.parent.mkdir(parents=True)
    target_db.parent.mkdir(parents=True)

    q_legacy = SQLiteJobQueue(db_path=legacy_db, recover=False)
    try:
        q_legacy.enqueue(Job(job_id="", name="from-legacy", handler_name="noop"))
    finally:
        q_legacy.shutdown()

    q_target = SQLiteJobQueue(db_path=target_db, recover=False)
    try:
        target_id = q_target.enqueue(Job(job_id="", name="from-target", handler_name="noop"))
    finally:
        q_target.shutdown()

    assert migrate_legacy_jobs_db(target_db, (legacy_db,)) is None
    assert legacy_db.exists()

    q_check = SQLiteJobQueue(db_path=target_db, recover=False)
    try:
        found = q_check.get_job(target_id)
        assert found is not None
        assert found.name == "from-target"
    finally:
        q_check.shutdown()


def test_default_db_path_migrates_data_dir_legacy_jobs_db(tmp_path: Path) -> None:
    """Opening the default queue migrates a legacy jobs.db in data_dir into state_dir."""
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    paths.data_dir.mkdir(parents=True)
    legacy_db = paths.data_dir / "jobs.db"

    q_old = SQLiteJobQueue(db_path=legacy_db, recover=False)
    try:
        job_id = q_old.enqueue(Job(job_id="", name="pre-upgrade", handler_name="noop"))
    finally:
        q_old.shutdown()

    with patch("hachi.core.config._paths.get_hachi_paths", return_value=paths):
        resolved = _default_db_path()
    assert resolved == paths.jobs_db
    assert paths.jobs_db.exists()
    assert not legacy_db.exists()

    q_new = SQLiteJobQueue(db_path=resolved, recover=False)
    try:
        found = q_new.get_job(job_id)
        assert found is not None
        assert found.name == "pre-upgrade"
    finally:
        q_new.shutdown()


def test_backup_and_restore_include_runs_jobs_files_blobs_schedules_skills_and_brain(
    tmp_path: Path,
) -> None:
    """Backup and restore must include runs, jobs, files, blobs, schedules, skills, and brain."""
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for d in (paths.config_dir, paths.data_dir, paths.cache_dir, paths.state_dir):
        d.mkdir(parents=True, exist_ok=True)

    def _seed_db(db_path: Path, table: str, value: str) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY)")
            conn.execute(f"INSERT INTO {table} VALUES (?)", (value,))
            conn.commit()
        finally:
            conn.close()

    _seed_db(paths.sessions_db, "sessions", "sess-1")
    _seed_db(paths.data_dir / "runs.db", "runs", "run-1")
    _seed_db(paths.state_dir / "jobs.db", "jobs", "job-1")
    _seed_db(paths.files_db, "files", "file-1")

    paths.blobs_dir.mkdir(parents=True, exist_ok=True)
    (paths.blobs_dir / "blob-1").write_bytes(b"binary-payload")
    paths.schedules_file.write_text('[{"id": "sched-1"}]', encoding="utf-8")
    paths.skills_dir.mkdir(parents=True, exist_ok=True)
    (paths.skills_dir / "custom.og").write_text("::meta id: custom\n", encoding="utf-8")
    paths.brain_file.write_text("::meta id: brain\n", encoding="utf-8")

    backup_dest = tmp_path / "backups"
    cli = CliRunner()
    with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths):
        res_backup = cli.invoke(app, ["backup", "--dest", str(backup_dest)])
    assert res_backup.exit_code == 0, res_backup.output
    [backup_dir] = list(backup_dest.iterdir())

    # Wipe live state before restore.
    for target in (
        paths.sessions_db,
        paths.data_dir / "runs.db",
        paths.state_dir / "jobs.db",
        paths.files_db,
        paths.schedules_file,
        paths.brain_file,
    ):
        target.unlink()
    shutil.rmtree(paths.blobs_dir)
    shutil.rmtree(paths.skills_dir)

    with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths):
        res_restore = cli.invoke(app, ["restore", str(backup_dir), "--yes"])
    assert res_restore.exit_code == 0, res_restore.output

    def _read_single_id(db_path: Path, table: str) -> str:
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute(f"SELECT id FROM {table}").fetchone()
            return str(row[0])
        finally:
            conn.close()

    assert _read_single_id(paths.sessions_db, "sessions") == "sess-1"
    assert _read_single_id(paths.data_dir / "runs.db", "runs") == "run-1"
    assert _read_single_id(paths.state_dir / "jobs.db", "jobs") == "job-1"
    assert _read_single_id(paths.files_db, "files") == "file-1"
    assert (paths.blobs_dir / "blob-1").read_bytes() == b"binary-payload"
    assert json.loads(paths.schedules_file.read_text(encoding="utf-8")) == [{"id": "sched-1"}]
    assert "custom" in (paths.skills_dir / "custom.og").read_text(encoding="utf-8")
    assert "brain" in paths.brain_file.read_text(encoding="utf-8")


def test_find_damaged_uses_unified_hachi_paths_jobs_db(tmp_path: Path) -> None:
    """damaged_databases.find_damaged must inspect HachiPaths.jobs_db."""
    from hachi.cli.damaged_databases import find_damaged

    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    paths.jobs_db.write_bytes(b"corrupt sqlite header")

    with patch("hachi.cli.damaged_databases.get_hachi_paths", return_value=paths):
        damaged = find_damaged(thorough=True)

    assert [db.path for db in damaged] == [paths.jobs_db]
