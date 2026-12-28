"""Feed a question's history through Hachi's write path, session by session.

:func:`ingest` measures the whole path. Each exchange goes through ``MemoryManager``, as
after a real turn. The job it queues runs through
Hachi's own handler, with the benchmark's model client and a writer that stamps the
session's date. Each session ends with its episode, as at shutdown.

:func:`store_raw` skips extraction and stores every exchange as it was said, so recall
can be measured on its own, without model calls. :func:`store_messages` fills only the
log of past sessions, which measures a version's recall of past messages.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from benchmarks.longmemeval.dataset import Exchange, Question, Session
from benchmarks.longmemeval.model import CachedClient, ModelCallError, prompt_tokens
from benchmarks.longmemeval.scoring import Source
from hachi.core.config import get_hachi_paths
from hachi.core.llm import Message
from hachi.core.memory import (
    FTS5MemoryProvider,
    MemoryIndex,
    MemoryManager,
    MemoryNode,
    MemoryRecords,
    MemoryWriter,
    save_session_episode,
)
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.core.sessions import SessionStore
from hachi.jobs.queue import InMemoryJobQueue, Job, JobStatus

# The jobs that write memory after a turn. A write path that queues another job stops
# the run, so the benchmark can't silently skip it.
_WRITE_HANDLERS: dict[str, Callable[..., str]] = {"extract_fact": handle_extract_fact}


@dataclass(frozen=True, slots=True)
class Home:
    """The Hachi folders of one question, laid out as the XDG variables expect them."""

    root: Path

    @property
    def memory_dir(self) -> Path:
        """The ``.og`` memory files."""
        return self.root / "data" / "hachi" / "memory"

    @property
    def state_dir(self) -> Path:
        """The databases."""
        return self.root / "state" / "hachi"

    @property
    def sessions_db(self) -> Path:
        """The log of past sessions."""
        return self.state_dir / "sessions.db"


def require_home(home: Home) -> None:
    """Refuse to go on when Hachi would use any other folder, such as the user's own.

    Raises:
        RuntimeError: When the environment points Hachi's memory somewhere else.
    """
    used = get_hachi_paths().memory_dir
    if used.resolve() != home.memory_dir.resolve():
        raise RuntimeError(f"Hachi would use {used}, not the home in {home.root}")


class StoredItem(BaseModel):
    """A memory node and where its text came from."""

    model_config = ConfigDict(frozen=True)

    text: str
    session: str
    exchange: int | None

    @property
    def source(self) -> Source:
        """The session and exchange the text was written from."""
        return Source(self.session, self.exchange)


# How an extraction job may end when Hachi did what it does for a real turn. In an "error"
# job the model answered and Hachi couldn't use the reply. Any other status, such as a
# missing key, means that the exchange never got its chance.
_FINISHED = re.compile(r"extracted_typed:\d+|error:.*|skipped:(too_short|empty_text|no_tool_call)")


class IngestReport(BaseModel):
    """What the write path stored for one question, and what it took.

    Attributes:
        items: Every node in the memory files, by its id in the index.
        overwritten: How many times a later exchange replaced a node's text.
        statuses: How many extraction jobs ended with each status.
        exchanges: How many exchanges went in.
        model_seconds: How long the extraction calls took in total.
        write_seconds: How long everything but the model took in total.
        input_tokens: Tokens the extraction prompts used.
        output_tokens: Tokens the extraction replies used.
    """

    items: dict[str, StoredItem]
    overwritten: int
    statuses: dict[str, int]
    exchanges: int
    model_seconds: float
    write_seconds: float
    input_tokens: int
    output_tokens: int


class DatedMemoryWriter(MemoryWriter):
    """Hachi's writer, with the clock set to when the session took place.

    Extraction has no way to pass a past date, so without this every node would carry
    the time of the benchmark run.
    """

    now: datetime = datetime.min

    def write_nodes(self, nodes: list[MemoryNode], session_id: str = "", by_agent: str = "") -> int:
        """Stamp the session's time on each node, then write it as Hachi does."""
        stamp = self.now.strftime("%Y-%m-%dT%H:%M:%SZ")
        dated = [replace(node, updated=stamp) for node in nodes]
        return super().write_nodes(dated, session_id=session_id, by_agent=by_agent)


@dataclass(slots=True)
class _Ledger:
    """Tracks which exchange each node's current text came from."""

    index: MemoryIndex
    items: dict[str, StoredItem] = field(default_factory=dict)
    overwritten: int = 0

    def record(self, session: str, exchange: int | None) -> None:
        """Credit every new or changed node to one exchange, or to a whole session."""
        known = self.items
        self.items = {}
        for node_id, text in self.index.read_node_texts().items():
            item = known.get(node_id)
            if item is None or item.text != text:
                self.overwritten += item is not None
                item = StoredItem(text=text, session=session, exchange=exchange)
            self.items[node_id] = item


@dataclass(slots=True)
class _WritePath:
    """Hachi's memory and session log for one home, opened for writing."""

    home: Home
    index: MemoryIndex
    writer: DatedMemoryWriter
    provider: FTS5MemoryProvider
    store: SessionStore

    def open_session(self, question: Question, session: Session, model: str) -> str:
        """Start a logged session, with its own date and an id that never changes.

        The store always draws a random id and writes the current time. Hachi shows the
        id and the date to the model, so without this a rerun would send other prompts.
        """
        drawn = self.store.start_session(model=model)
        session_id = hashlib.sha256(f"{question.id}:{session.id}".encode()).hexdigest()[:16]
        with closing(sqlite3.connect(self.home.sessions_db)) as conn, conn:
            conn.execute(
                "UPDATE sessions SET id = ?, started_at = ? WHERE id = ?",
                (session_id, session.date.isoformat(), drawn),
            )
        return session_id

    def log_exchange(self, session_id: str, exchange: Exchange, model: str) -> None:
        """Log an exchange as a finished turn does. Some have only one of the messages."""
        if exchange.user:
            self.store.log_message(session_id, "user", exchange.user)
        if exchange.assistant:
            self.store.log_message(session_id, "assistant", exchange.assistant, model=model)
        self.store.log_interaction(
            session_id=session_id,
            turn_id=None,
            user_input=exchange.user,
            agent_output=exchange.assistant,
        )
        _record_origin(self.store, session_id)

    def close(self) -> None:
        """Close the session log, and date its messages, one minute apart in each session."""
        self.store.shutdown()
        with closing(sqlite3.connect(self.home.sessions_db)) as conn, conn:
            conn.execute(
                "UPDATE messages SET timestamp = strftime('%Y-%m-%dT%H:%M:%S',"
                " (SELECT started_at FROM sessions WHERE id = messages.session_id),"
                " (SELECT COUNT(*) FROM messages AS earlier"
                " WHERE earlier.session_id = messages.session_id AND earlier.id < messages.id)"
                " || ' minutes')"
            )


def _record_origin(store: SessionStore, session_id: str) -> None:
    """Record that a person typed the newest message and that its answer used no tools.

    A turn records this, and without it Hachi doesn't recall the answer. The benchmark
    measures several versions of Hachi: older ones have no such record, and one release
    called it ``record_tools``.
    """
    turns: Any = getattr(store, "turns", None)
    if hasattr(turns, "record_origin"):
        turns.record_origin(session_id, surface="cli", tools=[])
    elif hasattr(turns, "record_tools"):
        turns.record_tools(session_id, [])


def _open_write_path(home: Home) -> _WritePath:
    index = MemoryIndex(memory_dir=home.memory_dir, db_path=home.state_dir / "memory_index.db")
    records = MemoryRecords(home.state_dir / "memory_records.db")
    writer = DatedMemoryWriter(home.memory_dir, graph_index=index, records=records)
    provider = FTS5MemoryProvider()
    provider.attach_memory_files(index, writer)
    store = SessionStore(db_path=str(home.sessions_db))
    return _WritePath(home, index, writer, provider, store)


def ingest(question: Question, home: Home, client: CachedClient) -> IngestReport:
    """Write a question's whole history into a new Hachi home.

    Args:
        question: The question, with the history to write.
        home: An empty home.
        client: The model client that extraction calls.

    Returns:
        What was stored.

    Raises:
        ModelCallError: When an extraction call failed or was skipped. Hachi would go
            on without that exchange, which the score must not blame on its memory.
    """
    path = _open_write_path(home)
    ledger = _Ledger(path.index)
    statuses: Counter[str] = Counter()
    started = time.perf_counter()
    try:
        for session in question.sessions:
            session_id = path.open_session(question, session, client.model)
            statuses.update(_replay_session(session, session_id, path, client, ledger))
            save_session_episode(path.provider, path.store, session_id)
            ledger.record(session.id, None)
    finally:
        path.close()
    if skipped := [status for status in statuses if not _FINISHED.fullmatch(status)]:
        raise ModelCallError(f"Hachi skipped extraction: {', '.join(skipped)}")
    return IngestReport(
        items=ledger.items,
        overwritten=ledger.overwritten,
        statuses=dict(statuses),
        exchanges=sum(len(session.exchanges) for session in question.sessions),
        model_seconds=sum(reply.seconds for reply in client.replies),
        write_seconds=time.perf_counter() - started - client.waited,
        input_tokens=sum(prompt_tokens(reply.response) for reply in client.replies),
        output_tokens=sum(reply.response.usage.output_tokens for reply in client.replies),
    )


def store_raw(question: Question, home: Home) -> IngestReport:
    """Write every exchange of a history as one memory node, without a model.

    The nodes are events, which Hachi keeps in a file per session and leaves out of the
    fixed part of its prompt, so an exchange reaches the prompt only when recall finds it.

    Args:
        question: The question, with the history to write.
        home: An empty home.

    Returns:
        What was stored. Exchanges that Hachi's memory guard refused are missing.
    """
    path = _open_write_path(home)
    sources: dict[str, Source] = {}
    started = time.perf_counter()
    try:
        for session in question.sessions:
            session_id = path.open_session(question, session, "none")
            nodes: list[MemoryNode] = []
            for position, exchange in enumerate(session.exchanges):
                path.log_exchange(session_id, exchange, "none")
                name = f"exchange-{len(sources)}"
                sources[name] = Source(session.id, position)
                text = f"User: {exchange.user}\nAssistant: {exchange.assistant}"
                nodes.append(MemoryNode(name, "event", text, session_id=session_id))
            path.writer.now = session.date
            path.writer.write_nodes(nodes, session_id=session_id)
            save_session_episode(path.provider, path.store, session_id)
            sources[f"episode-{session_id}"] = Source(session.id)
    finally:
        path.close()
    items: dict[str, StoredItem] = {}
    for node_id, text in path.index.read_node_texts().items():
        source = sources[node_id.rpartition(":")[2]]
        items[node_id] = StoredItem(text=text, session=source.session, exchange=source.exchange)
    return IngestReport(
        items=items,
        overwritten=0,
        statuses={},
        exchanges=sum(len(session.exchanges) for session in question.sessions),
        model_seconds=0.0,
        write_seconds=time.perf_counter() - started,
        input_tokens=0,
        output_tokens=0,
    )


def store_messages(question: Question, home: Home) -> IngestReport:
    """Log a history's messages and store nothing in the memory, without a model.

    Args:
        question: The question, with the history to log.
        home: An empty home.

    Returns:
        A report without stored items.
    """
    path = _open_write_path(home)
    started = time.perf_counter()
    try:
        for session in question.sessions:
            session_id = path.open_session(question, session, "none")
            for exchange in session.exchanges:
                path.log_exchange(session_id, exchange, "none")
    finally:
        path.close()
    return IngestReport(
        items={},
        overwritten=0,
        statuses={},
        exchanges=sum(len(session.exchanges) for session in question.sessions),
        model_seconds=0.0,
        write_seconds=time.perf_counter() - started,
        input_tokens=0,
        output_tokens=0,
    )


def _replay_session(
    session: Session, session_id: str, path: _WritePath, client: CachedClient, ledger: _Ledger
) -> Counter[str]:
    queue = InMemoryJobQueue()
    manager = MemoryManager(job_queue=queue, llm_client=client)
    manager.set_memory_writer(path.writer)
    statuses: Counter[str] = Counter()
    for position, exchange in enumerate(session.exchanges):
        # One second apart, so facts from one session keep their order.
        path.writer.now = session.date + timedelta(seconds=position)
        manager.add_message(Message(role="user", content=exchange.user))
        manager.add_message(Message(role="assistant", content=exchange.assistant))
        path.log_exchange(session_id, exchange, client.model)
        _finish_turn(manager, exchange, session_id)
        for job in queue.get_pending(limit=100):
            queue.update_status(job.job_id, JobStatus.COMPLETED)
            if "said_on" in job.payload:  # The queue took today, not the day of the session.
                job.payload["said_on"] = session.date.date().isoformat()
            if status := _run_job(job, client, path.writer):
                statuses[status] += 1
        if client.errors:
            raise ModelCallError(f"extraction failed: {client.errors[-1]}") from client.errors[-1]
        ledger.record(session.id, position)
    return statuses


def _finish_turn(manager: MemoryManager, exchange: Exchange, session_id: str) -> None:
    """Queue the exchange's fact extraction as a turn of the measured version does.

    Newer versions read only what the user typed, and name the session. Older ones read
    the answer too.
    """
    queue_facts = getattr(manager, "queue_fact_extraction", None)
    if queue_facts is not None:
        manager.extracts_each_turn = False
        queue_facts(exchange.user, session_id=session_id)
    manager.complete_task(exchange.user, exchange.assistant)


def _run_job(job: Job, client: CachedClient, writer: MemoryWriter) -> str:
    """Run a job that writes memory, and skip the summaries of a long conversation."""
    if not job.handler_name:
        return ""
    if job.handler_name not in _WRITE_HANDLERS:
        raise ModelCallError(f"the write path queued {job.handler_name}, which ingest doesn't run")
    return _WRITE_HANDLERS[job.handler_name](
        **job.payload,
        _llm_client_factory=lambda: client,
        _memory_writer_factory=lambda: writer,
    )
