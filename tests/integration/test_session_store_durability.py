from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hachi.core.sessions import SessionStore, _open


def test_independent_store_connections_preserve_sqlite_integrity(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.db"
    store_count = 8
    messages_per_store = 40
    stores = [SessionStore(db_path=str(db_path)) for _ in range(store_count)]

    try:
        session_ids = [store.start_session(model="concurrent-test") for store in stores]
        start_together = threading.Barrier(store_count, timeout=10)

        def _write_messages(store_index: int) -> None:
            start_together.wait()
            for sequence in range(messages_per_store):
                stores[store_index].log_message(
                    session_ids[store_index],
                    "user",
                    f"store={store_index};message={sequence}",
                )
            stores[store_index].flush_sync()

        with ThreadPoolExecutor(max_workers=store_count) as executor:
            list(executor.map(_write_messages, range(store_count)))
    finally:
        for store in stores:
            store.shutdown()

    connection = sqlite3.connect(db_path)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_key_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        message_counts = [
            connection.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ?", (session_id,)
            ).fetchone()[0]
            for session_id in session_ids
        ]
    finally:
        connection.close()

    assert integrity == "ok"
    assert foreign_key_violations == []
    assert message_counts == [messages_per_store] * store_count


def test_session_store_recovers_after_writer_process_is_killed_mid_batch(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "sessions.db"
    child_script = """
import sys
import threading
from hachi.core.sessions import SessionStore

store = SessionStore(db_path=sys.argv[1])
session_id = store.start_session(model="recovery-test")
store.log_message(session_id, "user", "committed-before-crash")
store.flush_sync()
store.log_message(session_id, "user", "uncommitted-before-crash")
print(session_id, flush=True)
threading.Event().wait()
"""
    process = subprocess.Popen(
        [sys.executable, "-c", child_script, str(db_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout = process.stdout
    assert stdout is not None
    session_line: list[str] = []
    ready = threading.Event()

    def _read_session_id() -> None:
        session_line.append(stdout.readline())
        ready.set()

    reader = threading.Thread(target=_read_session_id, daemon=True)
    reader.start()
    try:
        assert ready.wait(timeout=10), "writer process did not log its pending message"
        assert len(session_line) == 1 and session_line[0].strip()
        session_id = session_line[0].strip()
        process.kill()
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        reader.join(timeout=10)
        assert not reader.is_alive(), "writer output reader did not stop"
        stdout.close()
        if process.stderr is not None:
            process.stderr.close()

    store = SessionStore(db_path=str(db_path))
    try:
        messages = store.get_session_messages(session_id)
        assert [message["content"] for message in messages] == ["committed-before-crash"]

        store.log_message(session_id, "user", "stored-after-restart")
        store.flush_sync()
        messages = store.get_session_messages(session_id)
        assert [message["content"] for message in messages] == [
            "committed-before-crash",
            "stored-after-restart",
        ]
    finally:
        store.shutdown()

    connection = sqlite3.connect(db_path)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_key_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        connection.close()

    assert integrity == "ok"
    assert foreign_key_violations == []


class _FailingPragmaConnection:
    """Real SQLite connection whose ``PRAGMA journal_mode=WAL`` fails on demand.

    ``sqlite3.Connection`` is a C type, so ``execute`` cannot be patched on it
    directly. SQLite is the one dependency Hachi does not control, and the
    Windows handle-release race cannot be triggered deterministically, so this
    wrapper reproduces the error SQLite reports.
    """

    def __init__(self, real: sqlite3.Connection, error: str | None) -> None:
        self._real = real
        self._error = error
        self.closed = False

    @property
    def row_factory(self):
        return self._real.row_factory

    @row_factory.setter
    def row_factory(self, value) -> None:
        self._real.row_factory = value

    def execute(self, sql: str, *args):
        if self._error and sql.strip().lower().startswith("pragma journal_mode"):
            raise sqlite3.OperationalError(self._error)
        return self._real.execute(sql, *args)

    def close(self) -> None:
        self.closed = True
        self._real.close()

    def __getattr__(self, name: str):
        return getattr(self._real, name)


def _fail_wal_pragma(
    monkeypatch: pytest.MonkeyPatch,
    *,
    failures: int | None,
    error: str = "disk I/O error",
) -> list[_FailingPragmaConnection]:
    """Make the first ``failures`` connections fail (``None`` = every one)."""
    opened: list[_FailingPragmaConnection] = []
    real_connect = sqlite3.connect

    def fake_connect(*args, **kwargs):
        should_fail = failures is None or len(opened) < failures
        real = real_connect(*args, **kwargs)
        conn = _FailingPragmaConnection(real, error if should_fail else None)
        opened.append(conn)
        return conn

    monkeypatch.setattr(_open.sqlite3, "connect", fake_connect)
    monkeypatch.setattr(SessionStore, "_OPEN_RETRY_DELAY_S", 0.0)
    return opened


@pytest.mark.parametrize("error", ["disk I/O error", "database is locked"])
def test_session_store_retries_transient_open_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    opened = _fail_wal_pragma(monkeypatch, failures=3, error=error)

    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        assert len(opened) == 4
        assert all(conn.closed for conn in opened[:3])
        assert not opened[3].closed
        session_id = store.start_session(model="retry-test")
        assert store.get_session_messages(session_id) == []
    finally:
        store.shutdown()


def test_session_store_retries_transient_connect_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = 0
    real_connect = sqlite3.connect

    def flaky_connect(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise sqlite3.OperationalError("disk I/O error")
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(_open.sqlite3, "connect", flaky_connect)
    monkeypatch.setattr(SessionStore, "_OPEN_RETRY_DELAY_S", 0.0)

    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        assert attempts == 3
        session_id = store.start_session(model="retry-test")
        assert store.get_session_messages(session_id) == []
    finally:
        store.shutdown()


def test_session_store_fails_fast_on_non_transient_open_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _fail_wal_pragma(monkeypatch, failures=None, error="unable to open database file")

    with pytest.raises(sqlite3.OperationalError, match="unable to open database file"):
        SessionStore(db_path=str(tmp_path / "sessions.db"))

    assert len(opened) == 1
    assert opened[0].closed


def test_session_store_gives_up_after_bounded_open_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _fail_wal_pragma(monkeypatch, failures=None)

    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        SessionStore(db_path=str(tmp_path / "sessions.db"))

    assert len(opened) == SessionStore._OPEN_ATTEMPTS
    assert all(conn.closed for conn in opened)
