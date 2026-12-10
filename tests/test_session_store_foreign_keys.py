from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hachi.core.sessions import SessionStore


def test_log_message_rejects_unknown_session_id(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        with pytest.raises(sqlite3.IntegrityError):
            store.log_message("missing-session", "user", "orphan")
    finally:
        store.shutdown()


def test_log_message_truncates_content_at_50k_boundary(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        session_id = store.start_session(model="test")
        exact = "a" * 50_000
        over = "b" * 50_001

        store.log_message(session_id, "assistant", exact)
        store.log_message(session_id, "assistant", over)

        rows = store._conn.execute(
            "SELECT content FROM messages WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()

        assert len(rows[0]["content"]) == 50_000
        assert len(rows[1]["content"]) == 50_000
        assert rows[0]["content"] == exact
        assert rows[1]["content"] == "b" * 50_000
    finally:
        store.shutdown()


def test_log_message_preserves_unicode_and_control_characters(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        session_id = store.start_session(model="test")
        payload = "unicode snowman: \u2603\ncontrol:\x00\x1f\nrtl:\u202e"

        store.log_message(session_id, "user", payload)
        row = store._conn.execute(
            "SELECT content FROM messages WHERE session_id = ? ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()

        assert row is not None
        assert row["content"] == payload
    finally:
        store.shutdown()


def test_concurrent_log_writes_remain_consistent(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        session_id = store.start_session(model="test")
        workers = 8
        per_worker = 40

        def _writer(worker_id: int) -> None:
            for i in range(per_worker):
                store.log_message(session_id, "user", f"w{worker_id}:{i}")

        threads = [threading.Thread(target=_writer, args=(idx,)) for idx in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        row = store._conn.execute(
            "SELECT COUNT(*) AS total FROM messages WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        assert row is not None
        assert row["total"] == workers * per_worker
    finally:
        store.shutdown()


def test_search_and_recent_reads_survive_parallel_writes_and_session_end(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        session_ids = [store.start_session(model="test") for _ in range(3)]
        errors: list[Exception] = []
        stop = threading.Event()

        def _writer(session_id: str, worker_id: int) -> None:
            try:
                for i in range(120):
                    store.log_message(session_id, "user", f"needle worker={worker_id} i={i}")
                    if i % 20 == 0:
                        time.sleep(0.001)
            except Exception as exc:  # pragma: no cover - diagnostic capture
                errors.append(exc)

        def _reader() -> None:
            try:
                while not stop.is_set():
                    store.search_sessions("needle", limit=20)
                    store.get_recent_sessions(limit=10)
            except Exception as exc:  # pragma: no cover - diagnostic capture
                errors.append(exc)

        def _ender() -> None:
            try:
                for session_id in session_ids:
                    time.sleep(0.002)
                    store.end_session(session_id)
            except Exception as exc:  # pragma: no cover - diagnostic capture
                errors.append(exc)

        writers = [
            threading.Thread(target=_writer, args=(session_id, idx))
            for idx, session_id in enumerate(session_ids)
        ]
        reader = threading.Thread(target=_reader)
        ender = threading.Thread(target=_ender)

        reader.start()
        ender.start()
        for thread in writers:
            thread.start()

        for thread in writers:
            thread.join()
        ender.join()
        stop.set()
        reader.join(timeout=1.0)

        assert errors == []

        found = store.search_sessions("needle", limit=50)
        assert found
        assert {row["session_id"] for row in found}.issubset(set(session_ids))

        recent = store.get_recent_sessions(limit=10)
        assert recent
        assert {row["id"] for row in recent}.issubset(set(session_ids))
    finally:
        store.shutdown()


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


def test_sqlite_recovers_after_writer_process_is_killed_mid_transaction(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "sessions.db"
    store = SessionStore(db_path=str(db_path))
    session_id = store.start_session(model="recovery-test")
    store.log_message(session_id, "user", "committed-before-crash")
    store.flush_sync()
    store.shutdown()

    child_script = """
import sqlite3
import sys
import threading

connection = sqlite3.connect(sys.argv[1])
connection.execute("PRAGMA journal_mode=WAL")
connection.execute("BEGIN IMMEDIATE")
connection.execute(
    "INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, ?, ?, ?)",
    (sys.argv[2], "user", "uncommitted-before-crash", "crash-test"),
)
print("READY", flush=True)
threading.Event().wait()
"""
    process = subprocess.Popen(
        [sys.executable, "-c", child_script, str(db_path), session_id],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout = process.stdout
    assert stdout is not None
    ready_line: list[str] = []
    ready = threading.Event()

    def _read_ready_signal() -> None:
        ready_line.append(stdout.readline())
        ready.set()

    reader = threading.Thread(target=_read_ready_signal, daemon=True)
    reader.start()
    try:
        assert ready.wait(timeout=10), "writer process did not reach its open transaction"
        assert ready_line == ["READY\n"]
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

    connection = sqlite3.connect(db_path)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_key_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        contents = [
            row[0]
            for row in connection.execute(
                "SELECT content FROM messages WHERE session_id = ? ORDER BY id",
                (session_id,),
            )
        ]
    finally:
        connection.close()

    assert integrity == "ok"
    assert foreign_key_violations == []
    assert contents == ["committed-before-crash"]
