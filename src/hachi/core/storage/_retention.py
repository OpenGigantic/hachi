"""SQLite retention pruning, orphan blob cleanup, WAL checkpointing, and vacuum (BB-1457)."""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

_TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")


@dataclass(frozen=True, slots=True)
class MaintenancePolicy:
    """Retention TTLs and compaction options for Hachi's local SQLite stores."""

    sessions_retention_days: int = 90
    runs_retention_days: int = 30
    dead_letter_retention_days: int = 14
    files_retention_days: int = 90
    orphan_blob_grace_seconds: float = 300.0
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
    gardener_auto_applied: int = 0
    gardener_pending_review: int = 0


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


def _prune_files_db(
    files_db: Path, *, older_than_days: int
) -> tuple[int, set[str] | None, list[str]]:
    """Delete expired rows from *files_db* and return (pruned_count, kept_refs, expired_refs).

    Returns ``kept_refs = None`` when *files_db* is missing, unreadable, or lacks
    the ``files`` table so callers never treat live blobs as orphans.
    """
    if not files_db.exists():
        return 0, None, []
    files_pruned = 0
    kept_refs: set[str] = set()
    expired_refs: list[str] = []
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(files_db), timeout=10)
        conn.execute("PRAGMA busy_timeout=5000")
        if not _table_exists(conn, "files"):
            return 0, None, []
        if older_than_days > 0:
            files_pruned, expired_refs = _delete_expired_file_rows(conn, older_than_days)
        for file_id, extracted_ref in conn.execute(
            "SELECT file_id, extracted_text_ref FROM files"
        ).fetchall():
            kept_refs.add(str(file_id))
            if extracted_ref:
                kept_refs.add(str(extracted_ref))
    except sqlite3.Error as exc:
        logger.warning("Skipping file retention sweep; cannot read %s: %s", files_db, exc)
        return 0, None, []
    finally:
        if conn is not None:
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


def _is_within_orphan_grace(entry: Path, cutoff_epoch: float | None) -> bool:
    """Return True when *entry* is too recent (or unreadable) to treat as an orphan."""
    if cutoff_epoch is None:
        return False
    try:
        return entry.stat().st_mtime >= cutoff_epoch
    except OSError:
        return True


def prune_files_and_orphan_blobs(
    files_db: Path,
    blobs_dir: Path,
    *,
    older_than_days: int,
    orphan_grace_seconds: float = 300.0,
) -> tuple[int, int]:
    """Prune expired file rows and delete their blobs plus aged unreferenced orphan blobs.

    Never sweeps orphan blobs when *files_db* is missing, unreadable, or lacks
    the ``files`` table, and skips blobs newer than *orphan_grace_seconds* so
    in-progress uploads are never deleted before their metadata row is committed.

    When *older_than_days* is zero or less, both the expired-row sweep and the
    orphan-blob sweep are skipped.

    Returns:
        ``(files_pruned, orphan_blobs_removed)``.
    """
    if older_than_days <= 0:
        return 0, 0
    files_pruned, kept_refs, expired_refs = _prune_files_db(
        files_db, older_than_days=older_than_days
    )
    if kept_refs is None or not blobs_dir.exists() or not blobs_dir.is_dir():
        return files_pruned, 0

    for ref in expired_refs:
        if ref not in kept_refs:
            _safe_unlink_blob(blobs_dir, ref)

    cutoff_epoch = time.time() - orphan_grace_seconds if orphan_grace_seconds > 0 else None
    orphans_removed = 0
    for entry in blobs_dir.iterdir():
        if entry.name.startswith(".") or not entry.is_file():
            continue
        if entry.name in kept_refs or _is_within_orphan_grace(entry, cutoff_epoch):
            continue
        if _safe_unlink_blob(blobs_dir, entry.name):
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
