"""The memory backends over the ``.og`` memory files.

``fts5_only`` searches them by keyword; ``sqlite`` adds vector search with
``sqlite-vec`` in the same index (ADR-0009).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from hachi.core.memory._embeddings import EmbeddingError, EmbeddingModelNotDownloadedError
from hachi.core.memory._listing import MemoryListing, file_listing
from hachi.core.memory._profiles import (
    Profile,
    count_profile,
    profile_file,
    profile_node,
    save_profile_fact,
)
from hachi.core.memory._provider import (
    MemoryCounts,
    MemoryProvider,
    MemoryUnavailableError,
)
from hachi.core.memory._redaction import redact_results, redact_text
from hachi.core.memory._snapshot import continue_snapshot, file_snapshot
from hachi.core.memory._turn_changes import note_saved_fact
from hachi.core.memory._vectors import VectorStore, drop_vectors
from hachi.core.memory._writer import fact_name
from hachi.core.security import scan as guard_scan

if TYPE_CHECKING:
    from collections.abc import Collection

    from hachi.core.memory._fact_sources import FactHistory, FactSource
    from hachi.core.memory._index import MemoryIndex
    from hachi.core.memory._records import Delegation, LoggedDelegation, MemoryRecords
    from hachi.core.memory._writer import MemoryWriter
    from hachi.core.providers import Embedder
    from hachi.core.sessions import TurnSpan

logger = logging.getLogger(__name__)


class FTS5MemoryProvider(MemoryProvider):
    """FTS5-only memory provider over the ``.og`` memory files.

    Reads from ``.og`` memory files via a MemoryIndex (FTS5 + graph expansion).
    Writes new facts as ``.og`` nodes via MemoryWriter.  It needs no embedding
    model, making this backend viable in offline / lightweight environments.

    Every write passes the memory guard first; a blocked one is kept in the
    attached :class:`MemoryRecords`, never in the memory files.

    Wired automatically when ``memory.backend = "fts5_only"`` in config.
    """

    reads_memory_files = True

    def __init__(self) -> None:
        self._graph_index: Any = None
        self._memory_writer: Any = None
        self._records: MemoryRecords | None = None
        self._brain_dir: str = ""

    def initialize(self, brain_dir: str) -> None:
        """Record brain_dir for lazy index/writer creation."""
        self._brain_dir = brain_dir

    def attach_graph_index(self, index: Any) -> None:
        """Bind the FTS5 MemoryIndex so search() can delegate to it."""
        self._graph_index = index

    def attach_memory_writer(self, writer: Any) -> None:
        """Bind the MemoryWriter so upsert() persists facts to .og files."""
        self._memory_writer = writer

    def attach_memory_files(self, index: MemoryIndex, writer: MemoryWriter) -> None:
        """Bind the keyword index and the writer over the memory files."""
        self.attach_graph_index(index)
        self.attach_memory_writer(writer)

    def attach_records(self, records: MemoryRecords) -> None:
        """Bind the store that keeps the writes the memory guard blocks."""
        self._records = records

    def _writer(self) -> MemoryWriter:
        if self._memory_writer is None:
            raise MemoryUnavailableError("no memory writer is attached")
        writer: MemoryWriter = self._memory_writer
        return writer

    def _blocked(self, content: str, category: str) -> str | None:
        """Return ``BLOCKED:<threat>`` and keep the write when the memory guard flags it."""
        is_safe, threat_id = guard_scan(content)
        if is_safe:
            return None
        threat = threat_id or "unknown"
        logger.warning("MemoryGuard blocked write: threat=%s content=%.80s", threat, content)
        if self._records is not None:
            self._records.quarantine(content, category, threat)
        return f"BLOCKED:{threat}"

    def upsert(self, content: str, category: str = "workspace_state") -> str:
        """Write a fact as an .og node through the MemoryWriter.

        Args:
            content: The fact to save.
            category: Stored with the fact as a keyword.

        Returns:
            The fact's id in the index, such as ``core_memory:fact-1a2b3c``, which
            search results show and :meth:`delete` takes, or ``BLOCKED:<threat>``
            when the memory guard flags it (BB-146).

        Raises:
            MemoryUnavailableError: When no MemoryWriter is attached.
            OSError: When the memory file can't be written.
        """
        # A failed write is raised, never reported as a saved fact (BB-140).
        writer = self._writer()
        blocked = self._blocked(content, category)
        if blocked:
            return blocked
        # write_fact writes core_memory.og; the id is the index's, so delete() takes it.
        fact_id = f"core_memory:{fact_name(content)}"
        is_new = self.read_fact(fact_id) is None
        writer.write_fact(content, category=category)
        return note_saved_fact(fact_id, is_new=is_new)

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """FTS5 similarity search via the attached MemoryIndex; episodes are left out."""
        from hachi.core.obs.instrumentation import observed_memory_recall

        with observed_memory_recall(backend="fts5"):
            return self._keyword_results(query, top_k, episodes=False)

    def _keyword_results(self, query: str, top_k: int, *, episodes: bool) -> list[dict[str, Any]]:
        if self._graph_index is None:
            return []
        try:
            results: list[dict[str, Any]] = self._graph_index.search(
                query, top_k=top_k, episodes=episodes
            )
            return redact_results(results)
        except Exception:
            # Boundary: recall goes on without the memory files when the index fails.
            logger.warning("Keyword memory search failed for %r", query[:80], exc_info=True)
            return []

    def save_episode(self, session_id: str, summary: str) -> str:
        """Write the episode to ``journal/<session_id>.og``, through the memory guard.

        Returns:
            The episode's id in the index, or ``BLOCKED:<threat>``.

        Raises:
            MemoryUnavailableError: When no MemoryWriter is attached.
        """
        writer = self._writer()
        blocked = self._blocked(summary, "episode")
        if blocked:
            return blocked
        writer.write_episode(session_id, summary)
        return f"journal/{session_id}:episode-{session_id}"

    def search_episodes(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        """Search the episodes in ``journal/`` by keyword."""
        return self._keyword_results(query, top_k, episodes=True)

    def log_delegation(self, delegation: Delegation) -> str:
        """Log to the attached :class:`MemoryRecords`, outside the memory files."""
        if self._records is None:
            return ""
        return self._records.log_delegation(delegation)

    def search_delegations(self, query: str, top_k: int = 10) -> list[LoggedDelegation]:  # noqa: ARG002 (the log isn't indexed)
        """Return the newest logged delegations.

        The log is kept out of the search index (ADR-0009), so the query doesn't rank them.
        """
        if self._records is None:
            return []
        return [
            replace(logged, text=redact_text(logged.text))
            for logged in self._records.read_delegations(top_k)
        ]

    def delete(self, fact_id: str) -> bool:
        """Remove a fact, given its id in the index, from its memory file."""
        return self.forget_fact(fact_id) is not None

    def read_fact(self, fact_id: str) -> FactHistory | None:
        """Return what a fact and its older versions say, and which messages taught them."""
        if self._memory_writer is None:
            return None
        found: FactHistory | None = self._memory_writer.read_fact(fact_id)
        return found

    def add_fact_source(self, fact_id: str, source: FactSource) -> None:
        """Name a message that taught a fact."""
        if self._memory_writer is not None:
            self._memory_writer.add_source(fact_id, source)

    def has_episode(self, session_id: str) -> bool:
        """Return whether ``journal/`` holds a digest of a conversation."""
        digest = f"journal/{session_id}:episode-{session_id}"
        return self._memory_writer is not None and self._memory_writer.read_fact(digest) is not None

    def forget_fact(self, fact_id: str) -> FactHistory | None:
        """Remove a fact and its older versions, and say which messages taught it."""
        if self._memory_writer is None:
            return None
        forgotten: FactHistory | None = self._memory_writer.forget_fact(fact_id)
        self._overwrite_forgotten()
        return forgotten

    def read_facts_of(
        self, session_ids: Collection[str], *, with_ended: bool = False
    ) -> dict[str, str]:
        """Return the facts that only some conversations taught, by id."""
        if self._memory_writer is None:
            return {}
        facts: dict[str, str] = self._memory_writer.read_facts_of(
            session_ids, with_ended=with_ended
        )
        return facts

    def forget_sessions(self, session_ids: Collection[str], *, with_facts: bool) -> int:
        """Remove conversations' digests, and on request the facts that only they taught."""
        if self._records is not None:
            self._records.forget_sessions(session_ids)
        if self._memory_writer is None:
            return 0
        removed = int(self._memory_writer.forget_sessions(session_ids, with_facts=with_facts))
        self._overwrite_forgotten()
        return removed

    def forget_delegations(self, span: TurnSpan) -> list[str]:
        """Remove the tasks that a turn gave to sub-agents, and what was learned from them.

        The facts go first, because only the log says which ones they are.
        """
        if self._records is None:
            return []
        learned = {f"core_memory:{fact_name(fact)}" for fact in self._records.read_facts_of(span)}
        gone: list[str] = []
        for fact_id in learned:
            fact = self.read_fact(fact_id)
            # Another conversation can have taught it too, or nobody knows which one (0.4.0).
            if fact and {source.session_id for source in fact.sources} == {span.session_id}:
                self.forget_fact(fact_id)
                gone.extend(fact.texts)
        self._records.forget_turn(span)
        return gone

    def _overwrite_forgotten(self) -> None:
        """Take what facts that are gone said out of the search index's file."""
        if self._graph_index is not None:
            self._graph_index.overwrite_deleted()

    def save_profile_fact(self, profile: Profile, content: str, category: str) -> str:
        """Save to ``profile.og`` or ``agent.og``, with the profile limit and the guard."""
        writer = self._writer()
        if self._graph_index is None:
            raise MemoryUnavailableError("no memory index is attached")
        blocked = self._blocked(content, category)
        if blocked:
            return blocked
        node = profile_node(profile, content, category)
        is_new = self.read_fact(f"{profile_file(profile)}:{node.name}") is None
        fact_id = save_profile_fact(writer, self._graph_index, profile, content, category)
        return note_saved_fact(fact_id, is_new=is_new)

    def search_profile(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        """Search ``profile.og``."""
        if self._graph_index is None:
            return []
        results: list[dict[str, Any]] = self._graph_index.search(
            query, top_k, file_name=profile_file("user")
        )
        return redact_results(results)

    def delete_profile_fact(self, profile: Profile, fact_id: str) -> bool:
        """Remove a fact from ``profile.og`` or ``agent.og``; an id from another file is refused."""
        if not fact_id.startswith(f"{profile_file(profile)}:"):
            return False
        return self.delete(fact_id)

    def count_memory(self) -> MemoryCounts:
        """Count the facts in the memory files and the records kept beside them."""
        index: MemoryIndex | None = self._graph_index
        records = self._records
        return MemoryCounts(
            core_memory=index.count_facts() if index else 0,
            user_profile=index.count_file_nodes("profile", with_chats=True) if index else 0,
            agent_profile=index.count_file_nodes("agent", with_chats=True) if index else 0,
            delegation_log=records.count_delegations() if records is not None else 0,
            quarantine=records.count_quarantine() if records is not None else 0,
        )

    def count_profile(self, profile: Profile) -> int:
        """Count the facts in ``profile.og`` or ``agent.og`` that count toward the limit."""
        if self._graph_index is None:
            return 0
        return count_profile(self._graph_index, profile)

    def read_listing(self) -> MemoryListing:
        """List the facts in ``profile.og``, ``agent.og``, and the other memory files."""
        if self._graph_index is None:
            return MemoryListing()
        return file_listing(self._graph_index, self._records)

    def read_memory_snapshot(self) -> str:
        """Return the memory block from ``profile.og``, ``agent.og``, and the newest facts."""
        if self._graph_index is None:
            return ""
        return file_snapshot(self._graph_index)

    def continue_memory_snapshot(self, kept: str) -> tuple[str, str]:
        """Return *kept* and the new facts, or a new block if a fact of it is gone."""
        if self._graph_index is None:
            return "", ""
        return continue_snapshot(self._graph_index, kept)

    def shutdown(self) -> None:
        """No resources to release."""


class SqliteMemoryProvider(FTS5MemoryProvider):
    """Semantic memory on SQLite: vector and keyword search over the ``.og`` memory files.

    Vector results from ``sqlite-vec`` come first, closest first and within the
    distance cutoff. Keyword results from the FTS5 index in the same file fill the
    places left, so a fact that only keyword search finds appears when fewer vector
    results are close enough (ADR-0009). On the memory recall benchmark an
    equal-weight rank fusion ranked the right fact first less often for reworded
    questions.

    Facts are written to the ``.og`` files through the MemoryWriter, as on
    ``fts5_only``. The vectors follow the keyword index: after it refreshes, the next
    search embeds new or changed facts. When embedding or the vector index fails,
    search returns the keyword results and leaves vectors alone for five minutes.

    It extends the keyword provider so the gateway attaches the index and writer to
    it the same way. Wired automatically when ``memory.backend = "sqlite"`` in config.
    """

    _PAUSE_AFTER_FAILURE_SECONDS = 300.0

    def __init__(self, *, embedder: Embedder, recall_distance_max: float | None) -> None:
        """Create the provider.

        Args:
            embedder: The embedding model.
            recall_distance_max: Vector results farther than this cosine distance are
                dropped; None keeps them all. Keyword results are always kept.
        """
        super().__init__()
        self._embedder = embedder
        self._recall_distance_max = recall_distance_max
        self._vectors: VectorStore | None = None
        self._synced_at: str | None = None
        self._paused_until = 0.0
        self._lock = threading.Lock()

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Return the vector results for a query, then the keyword results they missed.

        Args:
            query: The text to search for.
            top_k: The most results to return.

        Returns:
            Ranked facts with id, content, category, timestamp, and raw_content.
        """
        return self._merged_results(query, top_k, episodes=False)

    def search_episodes(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        """Return the nearest episodes by vector, then the keyword results they missed."""
        return self._merged_results(query, top_k, episodes=True)

    def _merged_results(self, query: str, top_k: int, *, episodes: bool) -> list[dict[str, Any]]:
        from hachi.core.obs.instrumentation import observed_memory_recall

        with observed_memory_recall(backend="sqlite"):
            keyword = self._keyword_results(query, top_k, episodes=episodes)
            semantic = self._vector_results(query, top_k, episodes=episodes)
            found = {result["id"] for result in semantic}
            return (semantic + [result for result in keyword if result["id"] not in found])[:top_k]

    def _overwrite_forgotten(self) -> None:
        """Take what facts that are gone said out of the search index, and their vectors."""
        super()._overwrite_forgotten()
        index = self._graph_index
        if index is None:
            return
        try:
            with self._lock:
                drop_vectors(index.db_path, keep=index.read_node_texts())
        except (sqlite3.Error, ImportError):
            logger.warning("The vectors of forgotten facts go with the next search", exc_info=True)

    def _vector_results(self, query: str, top_k: int, *, episodes: bool) -> list[dict[str, str]]:
        index = self._graph_index
        if index is None or time.monotonic() < self._paused_until:
            return []
        try:
            with self._lock:
                if self._vectors is None:
                    self._vectors = VectorStore(index.db_path, self._embedder)
                refreshed_at = index.read_refresh_time()
                if refreshed_at != self._synced_at:
                    self._vectors.sync(index.read_node_texts(), index.read_episode_ids())
                    self._synced_at = refreshed_at
                hits = self._vectors.search(query, top_k, episodes=episodes)
        except EmbeddingModelNotDownloadedError as exc:
            self._paused_until = float("inf")
            logger.warning("%s Using keyword search instead.", exc)
            return []
        except (EmbeddingError, sqlite3.Error):
            self._paused_until = time.monotonic() + self._PAUSE_AFTER_FAILURE_SECONDS
            logger.warning(
                "Vector memory search failed, so recall uses keyword search for %d minutes",
                self._PAUSE_AFTER_FAILURE_SECONDS // 60,
                exc_info=True,
            )
            return []
        limit = self._recall_distance_max
        results: list[dict[str, str]] = redact_results(
            index.read_nodes(
                [hit.node_id for hit in hits if limit is None or hit.distance <= limit]
            )
        )
        return results
