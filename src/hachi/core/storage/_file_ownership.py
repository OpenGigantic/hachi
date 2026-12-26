"""Per-caller ownership table helpers for ``FileMetaStore`` (BB-347).

Ownership is stored in a dedicated ``file_owners(file_id, owner_token_hash)``
table rather than a single column on ``files``. Content-addressed ``file_id``
values deduplicate identical uploads across callers, so a join table grants
each uploader access without evicting prior owners or exposing token hashes on
``FileMeta`` JSON responses.
"""

from __future__ import annotations

import contextlib
import secrets
import sqlite3
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from hachi.core.storage._files import FileMeta

_FILE_OWNERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS file_owners (
    file_id          TEXT NOT NULL,
    owner_token_hash TEXT NOT NULL,
    PRIMARY KEY (file_id, owner_token_hash)
)
"""

_META_COLUMNS = (
    "file_id",
    "name",
    "media_type",
    "size",
    "status",
    "scan_status",
    "created_at",
    "extracted_text_ref",
    "problem",
)


def open_files_database(path: Path) -> sqlite3.Connection:
    """Open the database of uploaded files, whose rows can be read by column name."""
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def ensure_owner_table(conn: sqlite3.Connection) -> None:
    """Create the ``file_owners`` table if it does not already exist."""
    conn.execute(_FILE_OWNERS_SCHEMA)


def ensure_files_schema(
    conn: sqlite3.Connection,
    files_schema: str,
    migrations: Sequence[tuple[str, str]],
) -> None:
    """Initialize ``files`` and ``file_owners`` tables on *conn*, closing on error."""
    from hachi.core.storage._migrations import apply_migrations

    try:
        conn.execute(files_schema)
        ensure_owner_table(conn)
        conn.commit()
        apply_migrations(conn, "files", list(migrations))
    except Exception:
        conn.close()
        raise


def record_file_owner(
    conn: sqlite3.Connection,
    file_id: str,
    owner_token_hash: str | None,
) -> None:
    """Associate *owner_token_hash* with *file_id* when an owner hash is provided."""
    if owner_token_hash is None:
        return
    conn.execute(
        "INSERT OR IGNORE INTO file_owners (file_id, owner_token_hash) VALUES (?, ?)",
        (file_id, owner_token_hash),
    )


def save_meta_and_owner(
    conn: sqlite3.Connection,
    meta: FileMeta,
    owner_token_hash: str | None,
) -> None:
    """Persist *meta* and optional *owner_token_hash* atomically, closing *conn*."""
    with contextlib.closing(conn), conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO files
                (file_id, name, media_type, size, status, scan_status, created_at,
                 extracted_text_ref, problem)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                meta.file_id,
                meta.name,
                meta.media_type,
                meta.size,
                meta.status,
                meta.scan_status,
                meta.created_at,
                meta.extracted_text_ref,
                meta.problem,
            ),
        )
        record_file_owner(conn, meta.file_id, owner_token_hash)


def is_file_accessible(
    conn: sqlite3.Connection,
    file_id: str,
    caller_hash: str | None,
) -> bool:
    """Return True when *caller_hash* may access *file_id*, closing *conn*."""
    with contextlib.closing(conn):
        if caller_hash is None:
            return True
        rows = conn.execute(
            "SELECT owner_token_hash FROM file_owners WHERE file_id = ?",
            (file_id,),
        ).fetchall()
        if not rows:
            return True
        return any(secrets.compare_digest(str(row[0]), caller_hash) for row in rows)


def get_meta_with_access(
    conn: sqlite3.Connection,
    file_id: str,
    caller_hash: str | None,
) -> tuple[FileMeta | None, bool]:
    """Fetch metadata and caller accessibility for *file_id* in one query."""
    from hachi.core.storage._files import FileMeta

    with contextlib.closing(conn):
        if caller_hash is None:
            row = conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()
            return (None, False) if row is None else (FileMeta(**dict(row)), True)
        row = conn.execute(
            """
            SELECT f.file_id, f.name, f.media_type, f.size, f.status, f.scan_status,
                   f.created_at, f.extracted_text_ref, f.problem,
                   EXISTS (
                       SELECT 1 FROM file_owners o WHERE o.file_id = f.file_id
                   ) AS has_owners,
                   EXISTS (
                       SELECT 1 FROM file_owners o
                       WHERE o.file_id = f.file_id AND o.owner_token_hash = ?
                   ) AS is_owner
            FROM files f
            WHERE f.file_id = ?
            """,
            (caller_hash, file_id),
        ).fetchone()
    if row is None:
        return None, False
    accessible = (not bool(row["has_owners"])) or bool(row["is_owner"])
    meta = FileMeta(**{col: row[col] for col in _META_COLUMNS})
    return meta, accessible


def list_accessible_metas(
    conn: sqlite3.Connection,
    caller_hash: str | None,
) -> list[FileMeta]:
    """Return file records visible to *caller_hash* in a single SQL query."""
    from hachi.core.storage._files import FileMeta

    with contextlib.closing(conn):
        if caller_hash is None:
            rows = conn.execute("SELECT * FROM files ORDER BY created_at DESC").fetchall()
        else:
            rows = conn.execute(
                """
                SELECT f.*
                FROM files f
                WHERE NOT EXISTS (
                    SELECT 1 FROM file_owners o WHERE o.file_id = f.file_id
                )
                OR EXISTS (
                    SELECT 1 FROM file_owners o
                    WHERE o.file_id = f.file_id AND o.owner_token_hash = ?
                )
                ORDER BY f.created_at DESC
                """,
                (caller_hash,),
            ).fetchall()
    return [FileMeta(**dict(row)) for row in rows]


def get_accessible_metas(
    connect: Callable[[], sqlite3.Connection],
    file_ids: Sequence[str],
    caller_hash: str | None,
) -> dict[str, FileMeta]:
    """Batch-fetch accessible metadata for *file_ids* in one connection and query."""
    unique_ids = list(dict.fromkeys(file_ids))
    if not unique_ids:
        return {}
    from hachi.core.storage._files import FileMeta

    placeholders = ", ".join("?" for _ in unique_ids)
    with contextlib.closing(connect()) as conn:
        if caller_hash is None:
            rows = conn.execute(
                f"SELECT * FROM files WHERE file_id IN ({placeholders})",  # noqa: S608
                unique_ids,
            ).fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT f.*
                FROM files f
                WHERE f.file_id IN ({placeholders})
                  AND (
                      NOT EXISTS (
                          SELECT 1 FROM file_owners o WHERE o.file_id = f.file_id
                      )
                      OR EXISTS (
                          SELECT 1 FROM file_owners o
                          WHERE o.file_id = f.file_id AND o.owner_token_hash = ?
                      )
                  )
                """,  # noqa: S608
                [*unique_ids, caller_hash],
            ).fetchall()
    return {str(row["file_id"]): FileMeta(**dict(row)) for row in rows}
