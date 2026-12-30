"""What a session store does after a write that failed."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from hachi.core.sessions import SessionStore

_WRITES: dict[str, Callable[[SessionStore, str], object]] = {
    "title": lambda store, saved: store.set_session_title(saved, "First"),
    "cost": lambda store, saved: store.record_session_cost(saved, 10, 0.5),
    "daily cost": lambda store, _saved: store.record_daily_cost("2026-12-24", 0.5),
    "message": lambda store, saved: store.log_message(saved, "user", "hello"),
    "place": lambda store, saved: store.links.save_surface(saved, "web"),
    "origin": lambda store, saved: store.turns.record_origin(saved, surface="web", tools=[]),
    "turn": lambda store, saved: store.turns.names.name_newest(saved, "turn"),
}


@pytest.mark.parametrize("write", _WRITES)
def test_a_store_saves_again_after_the_database_was_locked(tmp_path: Path, write: str) -> None:
    """BB-732: SQLite refused every later write, because the failed one was still open."""
    path = tmp_path / "sessions.db"
    store, other = SessionStore(db_path=str(path)), SessionStore(db_path=str(path))
    saved = store.start_session(model="m")
    store._conn.execute("PRAGMA busy_timeout = 10")  # Not the 5 seconds that Hachi waits.
    with closing(sqlite3.connect(path, isolation_level=None)) as another_program:
        another_program.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            _WRITES[write](store, saved)
        another_program.execute("COMMIT")
    assert store.get_session(saved) is not None  # What it read had to stay as it was then.
    other.start_session(model="m")

    store.set_session_title(saved, "Later")

    assert [row["title"] for row in other.get_recent_sessions()] == ["Later"]
    store.shutdown()
    other.shutdown()


def test_a_write_that_fails_keeps_the_messages_before_it(tmp_path: Path) -> None:
    """The store commits messages in groups, so the first one isn't in the file yet."""
    path = str(tmp_path / "sessions.db")
    store = SessionStore(db_path=path)
    saved = store.start_session(model="m")
    store.log_message(saved, "user", "hello")

    with pytest.raises(sqlite3.IntegrityError):
        store.log_message("no such session", "user", "lost")
    store.shutdown()

    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT content FROM messages").fetchall() == [("hello",)]
