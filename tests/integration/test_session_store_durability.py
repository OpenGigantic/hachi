from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hachi.core.sessions import SessionStore

_TRANSIENT_SQLITE_ERRORS = ("disk i/o error", "database is locked")


def _open_store_with_retry(
    db_path: Path,
    *,
    attempts: int = 10,
    delay_seconds: float = 0.05,
) -> SessionStore:
    """Reopen SessionStore with bounded retries for transient Windows WAL handle cleanup."""
    for attempt in range(attempts):
        try:
            return SessionStore(db_path=str(db_path))
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            is_transient = any(token in message for token in _TRANSIENT_SQLITE_ERRORS)
            if not is_transient or attempt == attempts - 1:
                raise
            time.sleep(delay_seconds * (attempt + 1))
    raise AssertionError("unreachable")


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

    store = _open_store_with_retry(db_path)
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
