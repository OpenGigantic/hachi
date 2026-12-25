"""Regression tests for Wave 2 PR 4: channel reliability and complete SQLite backup/WAL."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import shutil
import sqlite3
import threading
import time
import urllib.parse
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from typer.testing import CliRunner

from hachi.channels.base import InboundMessage, OutboundMessage
from hachi.channels.polling import run_polling
from hachi.channels.router import ChannelRouter
from hachi.channels.runner import GatewaySessionRunner
from hachi.channels.telegram import TelegramAdapter
from hachi.channels.whatsapp import WhatsAppWebhookSecurity, WhatsAppWebhookServer
from hachi.cli.main import app
from hachi.core.config import HachiPaths, get_hachi_paths
from hachi.core.memory import MemoryIndex, MemoryRecords
from hachi.jobs.queue._sqlite import _default_db_path

if TYPE_CHECKING:
    from pathlib import Path


def _meta_payload(msg_id: str, text: str, sender: str = "+14155551234") -> bytes:
    return json.dumps(
        {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [],
                                "messages": [
                                    {
                                        "from": sender,
                                        "id": msg_id,
                                        "type": "text",
                                        "text": {"body": text},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ],
        }
    ).encode()


def _meta_sig(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_whatsapp_webhook_async_dispatch_acks_immediately_and_deduplicates_replays() -> None:
    """Async webhook mode must return 200 immediately and deduplicate repeated message IDs."""
    dispatched: list[InboundMessage] = []
    done = threading.Event()
    expected_count = 2

    def _slow_dispatcher(msg: InboundMessage) -> None:
        time.sleep(0.35)
        dispatched.append(msg)
        if len(dispatched) >= expected_count:
            done.set()

    secret = "wa-secret"
    security = WhatsAppWebhookSecurity(
        app_secret=secret,
        async_dispatch=True,
    )
    srv = WhatsAppWebhookServer.with_security(
        host="127.0.0.1",
        port=0,
        security=security,
        dispatcher=_slow_dispatcher,
        allowed_senders={"+14155551234"},
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        body1 = _meta_payload("wamid.dup-1", "first")
        headers1 = {
            "Content-Type": "application/json",
            "X-Hub-Signature-256": _meta_sig(body1, secret),
        }

        t0 = time.monotonic()
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.request("POST", "/", body=body1, headers=headers1)
        resp1 = conn.getresponse()
        resp1.read()
        conn.close()
        ack_elapsed = time.monotonic() - t0
        assert resp1.status == 200
        assert ack_elapsed < 0.2, f"Webhook blocked {ack_elapsed:.2f}s instead of acking async"

        # Replay of the exact same message ID must be ignored.
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.request("POST", "/", body=body1, headers=headers1)
        resp_dup = conn.getresponse()
        resp_dup.read()
        conn.close()
        assert resp_dup.status == 200

        # A distinct message ID must be dispatched.
        body2 = _meta_payload("wamid.new-2", "second")
        headers2 = {
            "Content-Type": "application/json",
            "X-Hub-Signature-256": _meta_sig(body2, secret),
        }
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.request("POST", "/", body=body2, headers=headers2)
        resp2 = conn.getresponse()
        resp2.read()
        conn.close()
        assert resp2.status == 200

        assert done.wait(timeout=3.0), "Background WhatsApp dispatches did not finish"
        time.sleep(0.1)
        assert [m.text for m in dispatched] == ["first", "second"]
        assert [m.message_id for m in dispatched] == ["wamid.dup-1", "wamid.new-2"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_whatsapp_twilio_deduplicates_by_message_sid() -> None:
    """Twilio replays with the same MessageSid must only dispatch once."""
    dispatched: list[InboundMessage] = []
    body = urllib.parse.urlencode(
        {
            "From": "whatsapp:+14155551234",
            "Body": "hello twilio",
            "MessageSid": "SM1234567890",
        }
    ).encode()
    security = WhatsAppWebhookSecurity(allow_unsigned=True)
    srv = WhatsAppWebhookServer.with_security(
        host="127.0.0.1",
        port=0,
        security=security,
        dispatcher=dispatched.append,
        allowed_senders={"+14155551234"},
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        for _ in range(2):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            conn.request(
                "POST",
                "/",
                body=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            resp = conn.getresponse()
            resp.read()
            conn.close()
            assert resp.status == 200
        assert len(dispatched) == 1
        assert dispatched[0].message_id == "SM1234567890"
    finally:
        srv.shutdown()
        srv.server_close()


def test_telegram_adapter_persists_offset_across_restarts_and_defers_commit(
    tmp_path: Path,
) -> None:
    """TelegramAdapter must persist offsets across restarts and defer writing until commit."""
    offset_file = tmp_path / "telegram_offset.txt"
    adapter = TelegramAdapter(
        "fake-token",
        offset_path=offset_file,
        defer_commit=True,
    )

    sample_response = {
        "ok": True,
        "result": [
            {
                "update_id": 100,
                "message": {"chat": {"id": 42}, "text": "one", "from": {"username": "u"}},
            },
            {
                "update_id": 101,
                "message": {"chat": {"id": 42}, "text": "two", "from": {"username": "u"}},
            },
        ],
    }
    with patch.object(adapter, "_call", return_value=sample_response):
        msgs = adapter.poll_once()

    assert [m.text for m in msgs] == ["one", "two"]
    # Before commit_offset(), a restart must not have skipped uncommitted updates.
    restarted_before_commit = TelegramAdapter(
        "fake-token",
        offset_path=offset_file,
        defer_commit=True,
    )
    assert restarted_before_commit._offset == 0

    # After commit_offset(), a restart resumes at update_id + 1 (102).
    adapter.commit_offset()
    restarted_after_commit = TelegramAdapter(
        "fake-token",
        offset_path=offset_file,
        defer_commit=True,
    )
    assert restarted_after_commit._offset == 102

    # run_polling must call commit_offset() after dispatching a batch.
    commits: list[bool] = []

    class _PollingAdapter:
        name = "telegram"

        def __init__(self) -> None:
            self._polled = False

        def poll_once(self) -> list[InboundMessage]:
            if self._polled:
                raise KeyboardInterrupt
            self._polled = True
            return [InboundMessage(channel="telegram", sender_id="42", text="hi")]

        def send(self, _msg: OutboundMessage) -> None:
            return None

        def commit_offset(self) -> None:
            commits.append(True)

    router = ChannelRouter(lambda _k, t: f"echo:{t}", allowlist=["42"])
    try:
        run_polling(_PollingAdapter(), router, interval=0.0)
    except KeyboardInterrupt:
        pass
    assert commits == [True]


def test_gateway_session_runner_boots_concurrently_across_senders_and_serializes_same_sender() -> (
    None
):
    """Slow boot for sender A must not block sender B, while same-sender turns serialize."""
    boot_started_a = threading.Event()
    release_boot_a = threading.Event()
    boot_calls = 0
    boot_lock = threading.Lock()
    active_same_sender = 0
    max_same_sender_concurrency = 0
    chat_lock = threading.Lock()

    class _FakeAgent:
        def __init__(self, label: str) -> None:
            self.label = label

        def chat(self, text: str) -> str:
            nonlocal active_same_sender, max_same_sender_concurrency
            if self.label == "fast":
                with chat_lock:
                    active_same_sender += 1
                    max_same_sender_concurrency = max(
                        max_same_sender_concurrency, active_same_sender
                    )
                time.sleep(0.08)
                with chat_lock:
                    active_same_sender -= 1
            return f"{self.label}:{text}"

        def shutdown(self) -> None:
            return None

    def _boot() -> Any:
        nonlocal boot_calls
        with boot_lock:
            boot_calls += 1
            idx = boot_calls
        if idx == 1:
            boot_started_a.set()
            release_boot_a.wait(timeout=3.0)
            return _FakeAgent("slow")
        return _FakeAgent("fast")

    runner = GatewaySessionRunner(boot=_boot)
    results: dict[str, str] = {}

    t_a = threading.Thread(
        target=lambda: results.__setitem__("a", runner("tg:sender-a", "hi-a")),
        daemon=True,
    )
    t_a.start()
    assert boot_started_a.wait(timeout=2.0)

    t0 = time.monotonic()
    res_b = runner("tg:sender-b", "hi-b")
    elapsed_b = time.monotonic() - t0
    release_boot_a.set()
    t_a.join(timeout=3.0)

    assert res_b == "fast:hi-b"
    assert results.get("a") == "slow:hi-a"
    assert elapsed_b < 0.25, f"Sender B was blocked {elapsed_b:.2f}s by sender A boot"

    # Two concurrent turns for the same sender must serialize.
    t1 = threading.Thread(target=lambda: runner("tg:sender-b", "turn1"), daemon=True)
    t2 = threading.Thread(target=lambda: runner("tg:sender-b", "turn2"), daemon=True)
    t1.start()
    t2.start()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)
    assert max_same_sender_concurrency == 1


def test_jobs_db_default_path_matches_hachi_paths() -> None:
    """SQLiteJobQueue default path must resolve through HachiPaths.jobs_db."""
    paths = get_hachi_paths()
    assert paths.jobs_db == paths.state_dir / "jobs.db"
    assert paths.runs_db == paths.data_dir / "runs.db"
    assert _default_db_path() == paths.jobs_db


def test_memory_index_and_records_enable_wal_and_busy_timeout(tmp_path: Path) -> None:
    """memory_index.db and memory_records.db must configure WAL mode and busy_timeout."""
    index = MemoryIndex(memory_dir=tmp_path / "memory", db_path=tmp_path / "memory_index.db")
    with index._conn() as conn:
        idx_mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        idx_timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
    assert idx_mode == "wal"
    assert idx_timeout >= 5000

    records = MemoryRecords(tmp_path / "memory_records.db")
    with records._connect() as conn:
        rec_mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        rec_timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
    assert rec_mode == "wal"
    assert rec_timeout >= 5000


def test_backup_and_restore_include_runs_jobs_files_blobs_schedules_skills_and_brain(
    tmp_path: Path,
) -> None:
    """Backup and restore must include runs, jobs, files, blobs, schedules, skills, and brain."""
    paths = HachiPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        state_dir=tmp_path / "state",
    )
    for d in (paths.config_dir, paths.data_dir, paths.cache_dir, paths.state_dir):
        d.mkdir(parents=True, exist_ok=True)

    def _seed_db(db_path: Path, table: str, value: str) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY)")
            conn.execute(f"INSERT INTO {table} VALUES (?)", (value,))
            conn.commit()
        finally:
            conn.close()

    _seed_db(paths.sessions_db, "sessions", "sess-1")
    _seed_db(paths.data_dir / "runs.db", "runs", "run-1")
    _seed_db(paths.state_dir / "jobs.db", "jobs", "job-1")
    _seed_db(paths.files_db, "files", "file-1")

    paths.blobs_dir.mkdir(parents=True, exist_ok=True)
    (paths.blobs_dir / "blob-1").write_bytes(b"binary-payload")
    paths.schedules_file.write_text('[{"id": "sched-1"}]', encoding="utf-8")
    paths.skills_dir.mkdir(parents=True, exist_ok=True)
    (paths.skills_dir / "custom.og").write_text("::meta id: custom\n", encoding="utf-8")
    paths.brain_file.write_text("::meta id: brain\n", encoding="utf-8")

    backup_dest = tmp_path / "backups"
    cli = CliRunner()
    with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths):
        res_backup = cli.invoke(app, ["backup", "--dest", str(backup_dest)])
    assert res_backup.exit_code == 0, res_backup.output
    [backup_dir] = list(backup_dest.iterdir())

    # Wipe live state before restore.
    for target in (
        paths.sessions_db,
        paths.data_dir / "runs.db",
        paths.state_dir / "jobs.db",
        paths.files_db,
        paths.schedules_file,
        paths.brain_file,
    ):
        target.unlink()
    shutil.rmtree(paths.blobs_dir)
    shutil.rmtree(paths.skills_dir)

    with patch("hachi.cli.commands.backup.get_hachi_paths", return_value=paths):
        res_restore = cli.invoke(app, ["restore", str(backup_dir), "--yes"])
    assert res_restore.exit_code == 0, res_restore.output

    def _read_single_id(db_path: Path, table: str) -> str:
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute(f"SELECT id FROM {table}").fetchone()
            return str(row[0])
        finally:
            conn.close()

    assert _read_single_id(paths.sessions_db, "sessions") == "sess-1"
    assert _read_single_id(paths.data_dir / "runs.db", "runs") == "run-1"
    assert _read_single_id(paths.state_dir / "jobs.db", "jobs") == "job-1"
    assert _read_single_id(paths.files_db, "files") == "file-1"
    assert (paths.blobs_dir / "blob-1").read_bytes() == b"binary-payload"
    assert json.loads(paths.schedules_file.read_text(encoding="utf-8")) == [{"id": "sched-1"}]
    assert "custom" in (paths.skills_dir / "custom.og").read_text(encoding="utf-8")
    assert "brain" in paths.brain_file.read_text(encoding="utf-8")
