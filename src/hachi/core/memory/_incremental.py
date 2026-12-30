"""Incremental file-level indexing helpers for :class:`~hachi.core.memory._index.MemoryIndex`.

Tracks each indexed ``.og`` file's ``mtime_ns``, byte size, and whether any of
its nodes carry a ``valid_until`` expiry edge so unchanged files skip disk reads,
OG parsing, and FTS5 rewrites.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path

_MEM_FILES_DDL = """
CREATE TABLE IF NOT EXISTS mem_files (
    rel_path   TEXT PRIMARY KEY,
    file_key   TEXT NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    size       INTEGER NOT NULL,
    has_expiry INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass(frozen=True, slots=True)
class FileStamp:
    """Stored metadata for one indexed ``.og`` file under ``memory/``."""

    rel_path: str
    file_key: str
    mtime_ns: int
    size: int
    has_expiry: bool = False


@dataclass(frozen=True, slots=True)
class DiskFile:
    """On-disk metadata for one ``.og`` file found during a scan."""

    rel_path: str
    file_key: str
    path: Path
    mtime_ns: int
    size: int


@dataclass(frozen=True, slots=True)
class RefreshPlan:
    """Diff between on-disk ``.og`` files and the ``mem_files`` table."""

    full_rebuild: bool
    removed: tuple[FileStamp, ...]
    dirty: tuple[DiskFile, ...]

    @property
    def has_changes(self) -> bool:
        """Return True when the index requires at least one write."""
        return self.full_rebuild or bool(self.removed) or bool(self.dirty)


@dataclass(frozen=True, slots=True)
class RefreshBatch:
    """Parsed rows and stamps produced for a :class:`RefreshPlan`."""

    parsed_nodes: list[dict[str, str | int]]
    updated_stamps: list[FileStamp]
    failed_rel_paths: set[str]
    refreshed_at: str


def ensure_mem_files_table(conn: sqlite3.Connection) -> None:
    """Create the ``mem_files`` tracking table if absent."""
    conn.executescript(_MEM_FILES_DDL)


def scan_og_files(memory_dir: Path) -> dict[str, DiskFile]:
    """Scan *memory_dir* for ``*.og`` files and return stat metadata keyed by POSIX relpath."""
    if not memory_dir.exists():
        return {}
    found: dict[str, DiskFile] = {}
    for og_file in memory_dir.rglob("*.og"):
        try:
            st = og_file.stat()
        except OSError:
            continue
        rel = og_file.relative_to(memory_dir)
        rel_posix = rel.as_posix()
        found[rel_posix] = DiskFile(
            rel_path=rel_posix,
            file_key=rel.with_suffix("").as_posix(),
            path=og_file,
            mtime_ns=st.st_mtime_ns,
            size=st.st_size,
        )
    return found


def load_stored_stamps(conn: sqlite3.Connection) -> dict[str, FileStamp]:
    """Read all tracked file stamps from ``mem_files``."""
    rows = conn.execute(
        "SELECT rel_path, file_key, mtime_ns, size, has_expiry FROM mem_files"
    ).fetchall()
    return {
        str(row["rel_path"]): FileStamp(
            rel_path=str(row["rel_path"]),
            file_key=str(row["file_key"]),
            mtime_ns=int(row["mtime_ns"]),
            size=int(row["size"]),
            has_expiry=bool(row["has_expiry"]),
        )
        for row in rows
    }


def plan_refresh(
    disk_files: dict[str, DiskFile],
    stored: dict[str, FileStamp],
    *,
    force: bool,
    existing_node_count: int,
) -> RefreshPlan:
    """Decide whether to do a full rebuild or an incremental per-file update.

    Files marked ``has_expiry=True`` are always re-checked because a node's
    ``valid_until`` date can pass without modifying the file's mtime.
    """
    if force or (not stored and existing_node_count > 0):
        return RefreshPlan(
            full_rebuild=True,
            removed=(),
            dirty=tuple(disk_files.values()),
        )

    removed = tuple(stamp for rel, stamp in stored.items() if rel not in disk_files)
    dirty: list[DiskFile] = []
    for rel, disk in disk_files.items():
        prev = stored.get(rel)
        if (
            prev is None
            or prev.mtime_ns != disk.mtime_ns
            or prev.size != disk.size
            or prev.has_expiry
        ):
            dirty.append(disk)
    return RefreshPlan(full_rebuild=False, removed=removed, dirty=tuple(dirty))


def _delete_file_rows(conn: sqlite3.Connection, file_key: str) -> None:
    """Delete all ``mem_nodes`` and ``mem_fts`` rows belonging to *file_key*."""
    prefix = f"{file_key}:"
    prefix_len = len(prefix)
    conn.execute("DELETE FROM mem_fts WHERE substr(node_id, 1, ?) = ?", (prefix_len, prefix))
    conn.execute("DELETE FROM mem_nodes WHERE substr(node_id, 1, ?) = ?", (prefix_len, prefix))


def apply_refresh(
    conn: sqlite3.Connection,
    *,
    plan: RefreshPlan,
    batch: RefreshBatch,
) -> int:
    """Apply an incremental or full refresh inside an open transaction.

    Returns:
        Total number of nodes in ``mem_nodes`` after the update.
    """
    if plan.full_rebuild:
        conn.execute("DELETE FROM mem_fts")
        conn.execute("DELETE FROM mem_nodes")
        conn.execute("DELETE FROM mem_files")
    else:
        for stamp in plan.removed:
            _delete_file_rows(conn, stamp.file_key)
            conn.execute("DELETE FROM mem_files WHERE rel_path = ?", (stamp.rel_path,))
        for disk in plan.dirty:
            _delete_file_rows(conn, disk.file_key)
            if disk.rel_path in batch.failed_rel_paths:
                conn.execute("DELETE FROM mem_files WHERE rel_path = ?", (disk.rel_path,))

    if batch.parsed_nodes:
        conn.executemany(
            "INSERT OR REPLACE INTO mem_nodes"
            " (node_id, file_stem, node_type, name, keywords, dense, updated_at,"
            " from_chat, always)"
            " VALUES (:node_id, :file_stem, :node_type,"
            " :name, :keywords, :dense, :updated_at, :from_chat, :always)",
            batch.parsed_nodes,
        )
        conn.executemany(
            "INSERT INTO mem_fts (node_id, pieces) VALUES (:node_id, :searchable)",
            batch.parsed_nodes,
        )

    if batch.updated_stamps:
        conn.executemany(
            "INSERT OR REPLACE INTO mem_files"
            " (rel_path, file_key, mtime_ns, size, has_expiry)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (s.rel_path, s.file_key, s.mtime_ns, s.size, int(s.has_expiry))
                for s in batch.updated_stamps
            ],
        )

    if plan.has_changes:
        conn.execute(
            "INSERT OR REPLACE INTO mem_meta (key, value) VALUES ('refreshed_at', ?)",
            (batch.refreshed_at,),
        )

    row: Any = conn.execute("SELECT COUNT(*) FROM mem_nodes").fetchone()
    return int(row[0]) if row else 0
