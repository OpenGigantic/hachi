"""Runtime storage maintenance orchestrator combining forgetting and SQLite compaction (BB-1457)."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from hachi.core.memory import MemoryGardener
from hachi.core.runtime.forgetting import Stores, forget_conversations_before, open_stores
from hachi.core.storage import (
    MaintenancePolicy,
    MaintenanceReport,
    checkpoint_and_compact_sqlite,
    prune_dead_letter_jobs,
    prune_files_and_orphan_blobs,
    prune_terminal_runs,
)

if TYPE_CHECKING:
    from hachi.core.config import HachiPaths

logger = logging.getLogger(__name__)


def _cutoff_iso(older_than_days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat()


def prune_old_sessions(stores: Stores, *, older_than_days: int) -> int:
    """Delete sessions older than *older_than_days* days and what belongs to them.

    Uses ``forget_conversations_before`` so paused or waiting runs, jobs,
    digests, and other leftovers of deleted conversations go too.

    Returns:
        The number of conversations deleted.
    """
    if older_than_days <= 0:
        return 0
    return forget_conversations_before(stores, _cutoff_iso(older_than_days))


def _run_memory_gardener(paths: HachiPaths) -> tuple[int, int]:
    """Run MemoryGardener when ``memory_dir`` exists and return (auto_applied, pending)."""
    if not paths.memory_dir.exists():
        return 0, 0
    try:
        result = MemoryGardener(paths.memory_dir).run()
        return len(result.auto_applied), len(result.pending_review)
    except (OSError, ValueError) as exc:
        logger.warning("Storage maintenance skipped memory gardener: %s", exc)
        return 0, 0


def run_storage_maintenance(
    paths: HachiPaths,
    policy: MaintenancePolicy | None = None,
) -> MaintenanceReport:
    """Run retention pruning and SQLite WAL checkpoint/vacuum across all local stores."""
    cfg = policy or MaintenancePolicy()

    sessions_pruned = 0
    if cfg.sessions_retention_days > 0 and paths.sessions_db.exists():
        with open_stores(paths=paths) as stores:
            sessions_pruned = prune_old_sessions(
                stores, older_than_days=cfg.sessions_retention_days
            )
    runs_pruned = prune_terminal_runs(paths.runs_db, older_than_days=cfg.runs_retention_days)
    dead_letter_pruned = prune_dead_letter_jobs(
        paths.jobs_db, older_than_days=cfg.dead_letter_retention_days
    )
    files_pruned, orphans_removed = prune_files_and_orphan_blobs(
        paths.files_db,
        paths.blobs_dir,
        older_than_days=cfg.files_retention_days,
        orphan_grace_seconds=cfg.orphan_blob_grace_seconds,
    )

    compacted: list[str] = []
    reclaimed = 0
    if cfg.checkpoint_wal or cfg.vacuum:
        for db_path in (
            paths.sessions_db,
            paths.runs_db,
            paths.jobs_db,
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

    gardener_auto, gardener_pending = _run_memory_gardener(paths)

    return MaintenanceReport(
        sessions_pruned=sessions_pruned,
        runs_pruned=runs_pruned,
        dead_letter_jobs_pruned=dead_letter_pruned,
        files_pruned=files_pruned,
        orphan_blobs_removed=orphans_removed,
        databases_compacted=tuple(compacted),
        bytes_reclaimed=reclaimed,
        gardener_auto_applied=gardener_auto,
        gardener_pending_review=gardener_pending,
    )
