"""The plain baseline: raw exchanges in keyword and vector search, with no extraction.

It stores each exchange as it was said, with its date, and merges FTS5 and MiniLM
results by reciprocal rank. If Hachi's memory loses to this, extraction is costing
more than it adds.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

from benchmarks.longmemeval.dataset import Exchange, Question, Session, format_date
from benchmarks.longmemeval.scoring import Source
from hachi.core.memory import VectorStore, rrf_merge

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from hachi.core.providers import Embedder

# How many results each search hands to the merge.
_CANDIDATES = 50
_WORD = re.compile(r"\w+")


class PlainIndex:
    """Keyword and vector search over one question's raw exchanges."""

    def __init__(self, question: Question, db_path: Path, embedder: Embedder) -> None:
        """Index every exchange of the question's history.

        Args:
            question: The question whose history to index.
            db_path: A new SQLite file for both indexes.
            embedder: The embedding model, the same one Hachi uses.
        """
        self._db_path = db_path
        self._sources: dict[str, Source] = {}
        self._rendered: dict[str, str] = {}
        texts: dict[str, str] = {}
        for session in question.sessions:
            for position, exchange in enumerate(session.exchanges):
                item = f"{session.id}#{position}"
                self._sources[item] = Source(session.id, position)
                self._rendered[item] = render_exchange(session, exchange)
                texts[item] = f"{exchange.user}\n{exchange.assistant}"
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute(
                "CREATE VIRTUAL TABLE plain USING fts5"
                "(item UNINDEXED, text, tokenize='porter unicode61')"
            )
            conn.executemany("INSERT INTO plain (item, text) VALUES (?, ?)", texts.items())
        self._vectors = VectorStore(db_path, embedder)
        self._vectors.sync(texts)

    def search(self, query: str, top_k: int) -> list[str]:
        """Return the ids of the best exchanges, best first."""
        keyword = [{"id": item} for item in self._keyword_hits(query)]
        semantic = [{"id": hit.node_id} for hit in self._vectors.search(query, _CANDIDATES)]
        return [row["id"] for row in rrf_merge(semantic, keyword, top_k)]

    def _keyword_hits(self, query: str) -> list[str]:
        terms = " OR ".join(f'"{word}"' for word in dict.fromkeys(_WORD.findall(query.lower())))
        if not terms:
            return []
        with closing(sqlite3.connect(self._db_path)) as conn:
            rows = conn.execute(
                "SELECT item FROM plain WHERE plain MATCH ? ORDER BY bm25(plain) LIMIT ?",
                (terms, _CANDIDATES),
            ).fetchall()
        return [row[0] for row in rows]

    def source(self, item: str) -> Source:
        """Return where an exchange came from."""
        return self._sources[item]

    def render(self, items: Sequence[str]) -> str:
        """Write the exchanges out for the reader model, best first."""
        return "\n\n".join(self._rendered[item] for item in items)


def render_exchange(session: Session, exchange: Exchange) -> str:
    """Write one exchange with its date."""
    lines = [f"[{format_date(session.date)}]"]
    if exchange.user:
        lines.append(f"User: {exchange.user}")
    if exchange.assistant:
        lines.append(f"Assistant: {exchange.assistant}")
    return "\n".join(lines)


def render_sessions(sessions: Iterable[Session]) -> str:
    """Write whole sessions out for the reader model, in the order given."""
    return "\n\n".join(
        render_exchange(session, exchange) for session in sessions for exchange in session.exchanges
    )
