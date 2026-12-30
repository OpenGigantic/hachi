"""MemoryIndex: the read side of memory, an FTS5 index over memory/*.og files.

Provides BM25-scored symbolic retrieval over the user's personal memory graph
(profile.og, agent.og, projects/*.og, people/*.og, journal/*.og). The index
moves no data: it only reads from ``memory/*.og`` files, and can always be
rebuilt from them.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hachi.core.memory._incremental import (
    DiskFile,
    FileStamp,
    RefreshBatch,
    apply_refresh,
    ensure_mem_files_table,
    load_stored_stamps,
    plan_refresh,
    scan_og_files,
)
from hachi.core.memory._validity import has_ended, read_node_edges
from hachi.core.storage import (
    FTS_TOKENIZER,
    file_lock,
    is_damage,
    match_any_word,
    set_aside_database,
    split_unspaced,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from hachi.og_engine.parser import OGFile

logger = logging.getLogger(__name__)

_FTS5_SCHEMA = """
CREATE TABLE IF NOT EXISTS mem_nodes (
    node_id     TEXT PRIMARY KEY,
    file_stem   TEXT NOT NULL,
    node_type   TEXT NOT NULL DEFAULT 'fact',
    name        TEXT NOT NULL,
    keywords    TEXT NOT NULL DEFAULT '',
    dense       TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL,
    from_chat   INTEGER NOT NULL DEFAULT 0,
    always      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS mem_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

"""
# Another way to split text needs another column name: an index that was created with other SQL
# is replaced. Only version 0.4.0 fills "text", after someone goes back to it (BB-577).
_CREATE_TEXT_INDEX = (
    f'CREATE VIRTUAL TABLE mem_fts USING fts5(node_id, pieces, text, tokenize="{FTS_TOKENIZER}")'
)
# So many facts that matter in most conversations come before what the user asked to save.
_ALWAYS_SHOWN_FIRST = 10
_A_MARK = re.compile(r"^::", re.MULTILINE)  # The first line of each part of a memory file.
_USER_FACTS = """
SELECT node_id, node_type, dense, name, updated_at FROM (
    SELECT *, always AND from_chat AND :reserved >= row_number() OVER (
        PARTITION BY always AND from_chat ORDER BY updated_at DESC
    ) AS is_first
    FROM mem_nodes WHERE node_id LIKE 'profile:%' OR always
) ORDER BY is_first DESC, from_chat, always DESC, updated_at DESC LIMIT :limit
"""


def _read_text(og_file: Path) -> tuple[str, str]:
    """Return a file's text, and what is wrong with it, or an empty string.

    The text has a mark in place of each byte that isn't UTF-8.
    """
    try:
        text = og_file.read_text(encoding="utf-8-sig")  # Notepad can add a byte order mark.
    except UnicodeDecodeError:
        return og_file.read_text(encoding="utf-8-sig", errors="replace"), (
            "holds bytes that aren't UTF-8. Hachi shows \ufffd in their place. "
            "Save the file as UTF-8 to fix it."
        )
    # Hachi leaves the header even in a file whose facts are all deleted (BB-538).
    lines = [line for line in text.splitlines() if line.strip()]
    has_only_comments = bool(lines) and all(line.startswith("#") for line in lines)
    if "\0" in text or not (_A_MARK.search(text) or has_only_comments):
        return text, (
            "is damaged, or holds nothing that Hachi can read as memory. If facts are missing, "
            "copy the file from a backup."
        )
    return text, ""


class MemoryIndex:
    """SQLite FTS5 index over the ``memory/`` OG graph files.

    Usage::

        idx = MemoryIndex(memory_dir=paths.memory_dir, db_path=paths.memory_index_db)
        idx.refresh()                          # scan & index all memory/*.og files
        results = idx.search("database migration", top_k=5)

    Results are dicts with ``id``, ``content``, ``raw_content``, ``category``, and
    ``timestamp``, the shape every memory search returns.
    """

    def __init__(
        self,
        memory_dir: Path,
        db_path: Path,
    ) -> None:
        self._memory_dir = memory_dir
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._files_with_a_warning: set[Path] = set()
        self._init_db()

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(str(self._db_path), timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA secure_delete = ON")  # Overwrite forgotten facts on disk.
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with file_lock(self._db_path):  # Another process may be creating it now (BB-1428).
            self._create_or_replace_tables()

    def _create_or_replace_tables(self) -> None:
        try:
            self._create_tables()
        except sqlite3.DatabaseError as exc:
            if not is_damage(exc):
                raise
            # BB-1407: the memory files hold everything that is in the index.
            kept = set_aside_database(self._db_path)
            logger.warning(
                "The memory index was damaged, so Hachi is building a new one from your "
                "memory files. The damaged file is now %s.",
                kept,
            )
            self._create_tables()

    def _create_tables(self) -> None:
        with self._conn() as conn:
            conn.executescript(_FTS5_SCHEMA)
            ensure_mem_files_table(conn)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(mem_nodes)")}
            for name in {"from_chat", "always"} - columns:
                conn.execute(f"ALTER TABLE mem_nodes ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
            row = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'mem_fts'").fetchone()
            # An index that splits words another way is replaced.
            if row is None or row["sql"] != _CREATE_TEXT_INDEX:
                conn.execute("DROP TABLE IF EXISTS mem_fts")
                conn.execute(_CREATE_TEXT_INDEX)
                nodes = conn.execute("SELECT node_id, name, keywords, dense FROM mem_nodes")
                conn.executemany(
                    "INSERT INTO mem_fts (node_id, pieces) VALUES (?, ?)",
                    [(node_id, _pieces(*text)) for node_id, *text in nodes],
                )

    # ------------------------------------------------------------------
    # Indexing
    # ------------------------------------------------------------------

    def _report(self, og_file: Path, problem: str) -> None:
        """Log the *problem* of a file once, until the file is fine again."""
        if not problem:
            self._files_with_a_warning.discard(og_file)
        elif og_file not in self._files_with_a_warning:
            self._files_with_a_warning.add(og_file)
            logger.warning("%s %s", og_file, problem)

    def _parse_dirty_files(
        self,
        dirty: tuple[DiskFile, ...],
        parse_og_text: Callable[[str, str], OGFile],
    ) -> tuple[list[dict[str, str | int]], list[FileStamp], set[str]]:
        """Parse only the dirty ``.og`` files and return node rows and file stamps."""
        nodes: list[dict[str, str | int]] = []
        stamps: list[FileStamp] = []
        failed: set[str] = set()
        for disk in dirty:
            og_file = disk.path
            file_stem = og_file.stem
            try:
                text, problem = _read_text(og_file)
                parsed = parse_og_text(text, str(og_file))
                edges = read_node_edges(text)
                edited_at = datetime.fromtimestamp(disk.mtime_ns / 1_000_000_000, UTC).isoformat()
            except Exception as exc:
                self._report(og_file, f"can't be read, so its facts are missing: {exc}")
                failed.add(disk.rel_path)
                continue
            self._report(og_file, problem)
            needs_recheck = bool(problem) or any(
                bool(written.get("valid_until")) for written in edges.values()
            )
            stamps.append(
                FileStamp(
                    rel_path=disk.rel_path,
                    file_key=disk.file_key,
                    mtime_ns=disk.mtime_ns,
                    size=disk.size,
                    has_expiry=needs_recheck,
                )
            )
            for node in parsed.nodes:
                written = edges.get(node.name, {})
                if has_ended(written.get("valid_until", "")):
                    continue  # It stays in the file as history.
                # The same id on every OS, so it reads as a URL path (BB-144).
                node_id = f"{disk.file_key}:{node.name}"
                kw_text = " ".join(node.keywords)
                nodes.append(
                    {
                        "node_id": node_id,
                        "file_stem": file_stem,
                        "node_type": node.role or "fact",
                        "name": node.name,
                        "keywords": kw_text,
                        "dense": node.dense or "",
                        "updated_at": written.get("updated", edited_at),
                        "from_chat": int("evidence" in written),
                        "always": int("always" in written),
                        "searchable": _pieces(node.name, kw_text, node.dense),
                    }
                )
        return nodes, stamps, failed

    def refresh(self, *, force: bool = False) -> int:
        """Scan the memory dir and update only changed or removed files.

        Args:
            force: Rebuild the entire index from scratch when ``True``.

        Returns:
            Total node count in ``mem_nodes``.
        """
        disk_files = scan_og_files(self._memory_dir)
        with self._conn() as conn:
            stored = load_stored_stamps(conn)
            count_row = conn.execute("SELECT COUNT(*) FROM mem_nodes").fetchone()
            existing_count = int(count_row[0]) if count_row else 0
            # BB-577: an older 0.4.0 write populates mem_fts.text and leaves pieces NULL.
            legacy_row = conn.execute(
                "SELECT EXISTS(SELECT 1 FROM mem_fts WHERE pieces IS NULL)"
            ).fetchone()
            needs_full = force or bool(legacy_row and legacy_row[0])
            plan = plan_refresh(
                disk_files,
                stored,
                force=needs_full,
                existing_node_count=existing_count,
            )
            if not plan.has_changes:
                return existing_count

        parsed_nodes: list[dict[str, str | int]] = []
        updated_stamps: list[FileStamp] = []
        failed_paths: set[str] = set()
        if plan.dirty:
            try:
                from hachi.og_engine.parser import parse_og_text
            except ImportError:
                logger.warning("MemoryIndex: og_engine parser not available; index is empty")
                return 0
            parsed_nodes, updated_stamps, failed_paths = self._parse_dirty_files(
                plan.dirty, parse_og_text
            )

        batch = RefreshBatch(
            parsed_nodes=parsed_nodes,
            updated_stamps=updated_stamps,
            failed_rel_paths=failed_paths,
            refreshed_at=datetime.now(UTC).isoformat(),
        )
        with self._conn() as conn:
            total = apply_refresh(conn, plan=plan, batch=batch)

        logger.debug(
            "MemoryIndex: %d total nodes (%d dirty, %d removed, full=%s)",
            total,
            len(plan.dirty),
            len(plan.removed),
            plan.full_rebuild,
        )
        return total

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(
        self,
        query: str,
        top_k: int = 5,
        *,
        file_name: str | None = None,
        episodes: bool = False,
    ) -> list[dict[str, Any]]:
        """BM25-ranked search over memory nodes.

        Args:
            query: The text to search for.
            top_k: The most results to return.
            file_name: Only search one top-level memory file, such as ``profile``.
            episodes: Search only the session episodes; otherwise every node but them.

        Returns:
            Search results: ``{id, content, raw_content, category, timestamp}``.
        """
        words = match_any_word(_sanitize_fts5(query))
        if not words:
            return []

        try:
            with self._conn() as conn:
                rows = conn.execute(
                    """
                    SELECT n.node_id, n.node_type, n.dense, n.name, n.updated_at
                    FROM mem_fts AS f
                    JOIN mem_nodes n ON n.node_id = f.node_id
                    WHERE mem_fts MATCH ? AND (? IS NULL OR n.node_id LIKE ?)
                    AND (n.node_type = 'episode') = ?
                    ORDER BY bm25(mem_fts)
                    LIMIT ?
                    """,
                    (f"pieces : ({words})", file_name, f"{file_name}:%", episodes, top_k),
                ).fetchall()
        except sqlite3.OperationalError as exc:
            logger.debug("MemoryIndex search error (%s): %s", query, exc)
            return []

        return [_result(row) for row in rows]

    @property
    def db_path(self) -> Path:
        """The SQLite file that holds the index."""
        return self._db_path

    def read_refresh_time(self) -> str:
        """Return when the index was last rebuilt, or an empty string if it never was."""
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM mem_meta WHERE key = 'refreshed_at'").fetchone()
            return str(row[0]) if row else ""

    def read_file_nodes(
        self, file_name: str, limit: int, *, requested_first: bool = False
    ) -> list[dict[str, str]]:
        """Return the newest nodes of one top-level memory file, such as ``profile``.

        Args:
            file_name: The file's name without ``.og``; files in subfolders don't match.
            limit: The most nodes to return.
            requested_first: Put what Hachi was asked to save before what it saved on its
                own from a chat.

        Returns:
            Nodes shaped like search results, newest first.
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT node_id, node_type, dense, name, updated_at FROM mem_nodes"
                " WHERE node_id LIKE ? ORDER BY from_chat * ?, updated_at DESC LIMIT ?",
                (f"{file_name}:%", int(requested_first), limit),
            ).fetchall()
        return [_result(row) for row in rows]

    def read_user_facts(self, limit: int) -> list[dict[str, str]]:
        """Return the facts about the user that belong in every prompt.

        First come the newest facts from chats that matter in most conversations, whichever
        file they are in, then what the user asked to save, and then the others.

        Args:
            limit: The most facts to return.

        Returns:
            Facts shaped like search results.
        """
        with self._conn() as conn:
            rows = conn.execute(
                _USER_FACTS, {"limit": limit, "reserved": _ALWAYS_SHOWN_FIRST}
            ).fetchall()
        return [_result(row) for row in rows]

    def count_file_nodes(self, file_name: str, *, with_chats: bool) -> int:
        """Count the nodes of one top-level memory file.

        Args:
            file_name: The file's name without ``.og``.
            with_chats: Whether to count what Hachi saved on its own from chats, too.
        """
        with self._conn() as conn:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM mem_nodes WHERE node_id LIKE ? AND from_chat <= ?",
                (f"{file_name}:%", int(with_chats)),
            ).fetchone()
        return int(count)

    def read_recent_facts(self, limit: int) -> list[dict[str, str]]:
        """Return the newest fact and task nodes, outside the profile and agent files.

        Args:
            limit: The most nodes to return.

        Returns:
            Nodes shaped like search results, newest first.
        """
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT node_id, node_type, dense, name, updated_at FROM mem_nodes"
                " WHERE node_type IN ('fact', 'task')"
                " AND node_id NOT LIKE 'profile:%' AND node_id NOT LIKE 'agent:%'"
                " ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_result(row) for row in rows]

    def count_facts(self) -> int:
        """Return how many fact and task nodes there are outside the profile and agent files."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM mem_nodes WHERE node_type IN ('fact', 'task')"
                " AND node_id NOT LIKE 'profile:%' AND node_id NOT LIKE 'agent:%'"
            ).fetchone()
        return int(row[0])

    def read_node_texts(self) -> dict[str, str]:
        """Return each node's text, the fact itself or else its name, by node id."""
        with self._conn() as conn:
            rows = conn.execute("SELECT node_id, dense, name FROM mem_nodes").fetchall()
        return {row["node_id"]: row["dense"] or row["name"] for row in rows}

    def read_episode_ids(self) -> set[str]:
        """Return the ids of the session episode nodes."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT node_id FROM mem_nodes WHERE node_type = 'episode'"
            ).fetchall()
        return {row["node_id"] for row in rows}

    def read_nodes(self, node_ids: Sequence[str]) -> list[dict[str, str]]:
        """Return the nodes with these ids, shaped like search results and in the same order.

        Args:
            node_ids: The ids to look up; ids that aren't indexed are skipped.

        Returns:
            One result per indexed id.
        """
        if not node_ids:
            return []
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT node_id, node_type, dense, name, updated_at FROM mem_nodes"
                " WHERE node_id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(node_ids)),),
            ).fetchall()
        found = {row["node_id"]: _result(row) for row in rows}
        return [found[node_id] for node_id in node_ids if node_id in found]

    def overwrite_deleted(self) -> None:
        """Merge the word index, which otherwise keeps the words of deleted nodes for a while."""
        with self._conn() as conn:
            conn.execute("INSERT INTO mem_fts(mem_fts) VALUES ('optimize')")

    @property
    def node_count(self) -> int:
        """Number of indexed memory nodes."""
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) FROM mem_nodes").fetchone()
            return int(row[0]) if row else 0


def _pieces(name: str, keywords: str, dense: str) -> str:
    return split_unspaced(f"{name} {keywords} {dense}".strip())


def _result(row: sqlite3.Row) -> dict[str, str]:
    """Shape an indexed node as a search result."""
    return {
        "id": row["node_id"],
        "content": row["dense"] or row["name"],
        "raw_content": row["dense"] or row["name"],
        "category": row["node_type"],
        "timestamp": row["updated_at"],
    }


def _sanitize_fts5(query: str) -> str:
    """Strip FTS5 operator characters that would cause a syntax error."""
    # Remove characters that break FTS5 MATCH syntax
    unsafe = set("\"'()*^~:")
    cleaned = "".join(c for c in query if c not in unsafe)
    # Collapse whitespace and strip
    return " ".join(cleaned.split())


# ---------------------------------------------------------------------------
# RRF merge utility
# ---------------------------------------------------------------------------

_RRF_K = 60


def rrf_merge(
    list_a: list[dict[str, Any]],
    list_b: list[dict[str, Any]],
    top_k: int,
) -> list[dict[str, Any]]:
    """Reciprocal Rank Fusion of two ranked result lists.

    Both lists contain dicts with an ``id`` field. The merged list keeps at most
    ``top_k`` results, ranked by combined RRF score (higher = more relevant).
    """
    scores: dict[str, float] = {}
    all_results: dict[str, dict[str, Any]] = {}

    for rank, item in enumerate(list_a):
        iid = item["id"]
        scores[iid] = scores.get(iid, 0.0) + 1.0 / (_RRF_K + rank + 1)
        all_results[iid] = item

    for rank, item in enumerate(list_b):
        iid = item["id"]
        scores[iid] = scores.get(iid, 0.0) + 1.0 / (_RRF_K + rank + 1)
        all_results.setdefault(iid, item)

    merged = sorted(all_results.values(), key=lambda r: scores[r["id"]], reverse=True)
    return merged[:top_k]
