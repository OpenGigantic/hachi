"""SQLite retention pruning, orphan blob cleanup, WAL checkpointing, and vacuum (BB-374)."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.config import HachiPaths

logger = logging.getLogger(__name__)

_TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")


@dataclass(frozen=True, slots=True)
class MaintenancePolicy:
    """Retention TTLs and compaction options for Hachi's local SQLite stores."""

    sessions_retention_days: int = 90
    runs_retention_days: int = 30
    dead_letter_retention_days: int = 14
    files_retention_days: int = 90
    checkpoint_wal: bool = True
    vacuum: bool = True


@dataclass(frozen=True, slots=True)
class MaintenanceReport:
    """Summary of rows pruned, blobs removed, and SQLite space reclaimed."""

    sessions_pruned: int = 0
    runs_pruned: int = 0
    dead_letter_jobs_pruned: int = 0
    files_pruned: int = 0
    orphan_blobs_removed: int = 0
    databases_compacted: tuple[str, ...] = ()
    bytes_reclaimed: int = 0


def _cutoff_iso(older_than_days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat()


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _db_disk_bytes(db_path: Path) -> int:
    total = db_path.stat().st_size if db_path.exists() else 0
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            total += sidecar.stat().st_size
    return total


def prune_old_sessions(sessions_db: Path, *, older_than_days: int) -> int:
    """Delete sessions (and their messages) older than *older_than_days* days."""
    if older_than_days <= 0 or not sessions_db.exists():
        return 0
    cutoff = _cutoff_iso(older_than_days)
    conn = sqlite3.connect(str(sessions_db), timeout=10)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        if not _table_exists(conn, "sessions"):
            return 0
        with conn:
            if _table_exists(conn, "messages"):
                conn.execute(
                    "DELETE FROM messages WHERE session_id IN "
                    "(SELECT id FROM sessions WHERE started_at < ?)",
                    (cutoff,),
                )
            cursor = conn.execute("DELETE FROM sessions WHERE started_at < ?", (cutoff,))
            return int(cursor.rowcount or 0)
    finally:
        conn.close()


def prune_terminal_runs(runs_db: Path, *, older_than_days: int) -> int:
    """Delete terminal runs older than *older_than_days* days, preserving active runs."""
    if older_than_days <= 0 or not runs_db.exists():
        return 0
    cutoff = _cutoff_iso(older_than_days)
    conn = sqlite3.connect(str(runs_db), timeout=10)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        if not _table_exists(conn, "runs"):
            return 0
        with conn:
            cursor = conn.execute(
                "DELETE FROM runs WHERE status IN (?, ?, ?) AND updated_at < ?",
                (*_TERMINAL_RUN_STATUSES, cutoff),
            )
            return int(cursor.rowcount or 0)
    finally:
        conn.close()


def prune_dead_letter_jobs(jobs_db: Path, *, older_than_days: int) -> int:
    """Delete dead-letter jobs older than *older_than_days* days."""
    if older_than_days <= 0 or not jobs_db.exists():
        return 0
    cutoff = _cutoff_iso(older_than_days)
    conn = sqlite3.connect(str(jobs_db), timeout=10)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        if not _table_exists(conn, "jobs"):
            return 0
        with conn:
            cursor = conn.execute(
                "DELETE FROM jobs WHERE status = 'dead_letter' "
                "AND COALESCE(completed_at, created_at) < ?",
                (cutoff,),
            )
            return int(cursor.rowcount or 0)
    finally:
        conn.close()


def _safe_unlink_blob(blobs_dir: Path, relative_name: str) -> bool:
    """Delete *relative_name* inside *blobs_dir* only if it resolves within *blobs_dir*."""
    if not relative_name:
        return False
    root = blobs_dir.resolve()
    candidate = (root / relative_name).resolve()
    if root not in candidate.parents or not candidate.is_file():
        return False
    try:
        candidate.unlink()
    except OSError:
        return False
    return True


def _prune_files_db(files_db: Path, *, older_than_days: int) -> tuple[int, set[str], list[str]]:
    """Delete expired rows from *files_db* and return (pruned_count, kept_refs, expired_refs)."""
    if not files_db.exists():
        return 0, set(), []
    files_pruned = 0
    kept_refs: set[str] = set()
    expired_refs: list[str] = []
    conn = sqlite3.connect(str(files_db), timeout=10)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        if not _table_exists(conn, "files"):
            return 0, set(), []
        if older_than_days > 0:
            files_pruned, expired_refs = _delete_expired_file_rows(conn, older_than_days)
        for file_id, extracted_ref in conn.execute(
            "SELECT file_id, extracted_text_ref FROM files"
        ).fetchall():
            kept_refs.add(str(file_id))
            if extracted_ref:
                kept_refs.add(str(extracted_ref))
    finally:
        conn.close()
    return files_pruned, kept_refs, expired_refs


def _delete_expired_file_rows(
    conn: sqlite3.Connection, older_than_days: int
) -> tuple[int, list[str]]:
    """Delete expired rows from ``files`` (and ``file_owners`` if present)."""
    cutoff = _cutoff_iso(older_than_days)
    expired_rows = conn.execute(
        "SELECT file_id, extracted_text_ref FROM files WHERE created_at < ?",
        (cutoff,),
    ).fetchall()
    if not expired_rows:
        return 0, []
    expired_ids = [str(row[0]) for row in expired_rows]
    expired_refs: list[str] = []
    for file_id, extracted_ref in expired_rows:
        expired_refs.append(str(file_id))
        if extracted_ref:
            expired_refs.append(str(extracted_ref))
    with conn:
        if _table_exists(conn, "file_owners"):
            conn.executemany(
                "DELETE FROM file_owners WHERE file_id = ?",
                [(fid,) for fid in expired_ids],
            )
        cursor = conn.execute("DELETE FROM files WHERE created_at < ?", (cutoff,))
    return int(cursor.rowcount or 0), expired_refs


def prune_files_and_orphan_blobs(
    files_db: Path,
    blobs_dir: Path,
    *,
    older_than_days: int,
) -> tuple[int, int]:
    """Prune expired file rows and delete their blobs plus unreferenced orphan blobs.

    Returns:
        ``(files_pruned, orphan_blobs_removed)``.
    """
    files_pruned, kept_refs, expired_refs = _prune_files_db(
        files_db, older_than_days=older_than_days
    )
    if not blobs_dir.exists() or not blobs_dir.is_dir():
        return files_pruned, 0

    for ref in expired_refs:
        if ref not in kept_refs:
            _safe_unlink_blob(blobs_dir, ref)

    orphans_removed = 0
    for entry in blobs_dir.iterdir():
        if entry.name.startswith(".") or not entry.is_file():
            continue
        if entry.name not in kept_refs and _safe_unlink_blob(blobs_dir, entry.name):
            orphans_removed += 1

    return files_pruned, orphans_removed


def checkpoint_and_compact_sqlite(
    db_path: Path,
    *,
    checkpoint_wal: bool = True,
    vacuum: bool = True,
) -> int:
    """Truncate WAL frames and vacuum *db_path*, returning reclaimed disk bytes."""
    if not db_path.exists():
        return 0
    before_bytes = _db_disk_bytes(db_path)
    conn = sqlite3.connect(str(db_path), timeout=10, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        if checkpoint_wal:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if vacuum:
            conn.execute("VACUUM")
            if checkpoint_wal:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    after_bytes = _db_disk_bytes(db_path)
    return max(0, before_bytes - after_bytes)


def run_storage_maintenance(
    paths: HachiPaths,
    policy: MaintenancePolicy | None = None,
) -> MaintenanceReport:
    """Run retention pruning and SQLite WAL checkpoint/vacuum across all local stores."""
    cfg = policy or MaintenancePolicy()
    runs_db = getattr(paths, "runs_db", paths.data_dir / "runs.db")
    jobs_db = getattr(paths, "jobs_db", paths.state_dir / "jobs.db")

    sessions_pruned = prune_old_sessions(
        paths.sessions_db, older_than_days=cfg.sessions_retention_days
    )
    runs_pruned = prune_terminal_runs(runs_db, older_than_days=cfg.runs_retention_days)
    dead_letter_pruned = prune_dead_letter_jobs(
        jobs_db, older_than_days=cfg.dead_letter_retention_days
    )
    files_pruned, orphans_removed = prune_files_and_orphan_blobs(
        paths.files_db,
        paths.blobs_dir,
        older_than_days=cfg.files_retention_days,
    )

    compacted: list[str] = []
    reclaimed = 0
    if cfg.checkpoint_wal or cfg.vacuum:
        for db_path in (
            paths.sessions_db,
            runs_db,
            jobs_db,
            paths.files_db,
            paths.memory_index_db,
            paths.memory_records_db,
        ):
            if not db_path.exists():
                continue
            try:
                reclaimed += checkpoint_and_compact_sqlite(
                    db_path,
                    checkpoint_wal=cfg.checkpoint_wal,
                    vacuum=cfg.vacuum,
                )
                compacted.append(db_path.name)
            except sqlite3.Error as exc:
                logger.warning("Storage maintenance skipped %s: %s", db_path.name, exc)

    return MaintenanceReport(
        sessions_pruned=sessions_pruned,
        runs_pruned=runs_pruned,
        dead_letter_jobs_pruned=dead_letter_pruned,
        files_pruned=files_pruned,
        orphan_blobs_removed=orphans_removed,
        databases_compacted=tuple(compacted),
        bytes_reclaimed=reclaimed,
    )
