"""One-time WAL-checkpointed migration from legacy ``jobs.db`` locations (BB-1459)."""

from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.storage import file_lock

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)


def _checkpoint_sqlite_before_move(db_path: Path) -> None:
    """Flush WAL frames into *db_path* before relocating it."""
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=5)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        logger.debug("Skipping WAL checkpoint before migrating %s", db_path, exc_info=True)
    finally:
        if conn is not None:
            conn.close()


def migrate_legacy_jobs_db(
    target: Path,
    legacy_candidates: Sequence[Path],
) -> Path | None:
    """Move an existing legacy ``jobs.db`` (and WAL sidecars) to *target* once.

    Returns the legacy source path if a migration happened, or ``None`` when
    *target* already exists or no legacy file is present.
    """
    if target.exists():
        return None
    source = next((p for p in legacy_candidates if p != target and p.exists()), None)
    if source is None:
        return None

    target.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(target):
        if target.exists() or not source.exists():
            return None
        _checkpoint_sqlite_before_move(source)
        shutil.move(str(source), str(target))
        for suffix in ("-wal", "-shm"):
            sidecar_src = Path(f"{source}{suffix}")
            sidecar_dst = Path(f"{target}{suffix}")
            if sidecar_src.exists() and not sidecar_dst.exists():
                shutil.move(str(sidecar_src), str(sidecar_dst))
    logger.info("Migrated legacy jobs database from %s to %s", source, target)
    return source
