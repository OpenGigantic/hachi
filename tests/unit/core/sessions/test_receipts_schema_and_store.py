"""ADR-0011 Step 1 contract, schema, migration, redaction, verification, and undo store tests."""

from __future__ import annotations

import datetime
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from hachi.core.events import RECEIPT_RECORDED, UNDO_COMPLETED, VERIFICATION_COMPLETED
from hachi.core.sessions import (
    ActionError,
    ActionResult,
    ActionTarget,
    ApprovalRecord,
    CostRecord,
    EvidenceRef,
    PolicyRecord,
    Receipt,
    ReceiptImmutabilityError,
    ReceiptStorageError,
    SessionStore,
    StateSnapshot,
    VerificationCheck,
    bounded_snapshot,
    compute_input_hash,
    new_check_id,
    new_receipt_id,
    new_undo_token_id,
)

if TYPE_CHECKING:
    from pathlib import Path


def _synthetic_secret() -> str:
    """Build a synthetic token at runtime without committing a literal secret pattern."""
    return "sk" + "-ant-api03-" + ("A" * 48)


def _sample_receipt(
    *,
    session_id: str | None = "sess-1",
    turn_id: str | None = "aaaa0001",
    effect_status: str = "pending",
    reason: str = "Save deployment checklist",
) -> Receipt:
    return Receipt(
        session_id=session_id,
        turn_id=turn_id,
        actor="agent",
        tool="write_file",
        operation="write",
        target=ActionTarget(
            kind="file",
            id="deploy.md",
            label="deploy.md",
            canonical="/workspace/deploy.md",
        ),
        reason=reason,
        input_hash=compute_input_hash({"path": "deploy.md", "content": "hello"}),
        policy=PolicyRecord(decision="allowed", summary="Workspace write allowed", tier="guided"),
        effect_status=effect_status,  # type: ignore[arg-type]
        before=bounded_snapshot(
            kind="file",
            label="deploy.md",
            exists=False,
            summary="File did not exist before write.",
        ),
    )


def test_event_taxonomy_exports_match_adr_0011() -> None:
    assert RECEIPT_RECORDED == "receipt.recorded"
    assert VERIFICATION_COMPLETED == "verification.completed"
    assert UNDO_COMPLETED == "undo.completed"


def test_prefixed_ids_are_unique_and_validated() -> None:
    r1, r2 = new_receipt_id(), new_receipt_id()
    c1, c2 = new_check_id(), new_check_id()
    u1, u2 = new_undo_token_id(), new_undo_token_id()
    assert r1.startswith("rcpt_") and r1 != r2
    assert c1.startswith("chk_") and c1 != c2
    assert u1.startswith("utok_") and u1 != u2

    with pytest.raises(ValidationError):
        Receipt.model_validate({**_sample_receipt().model_dump(), "receipt_id": "bad_id"})
    with pytest.raises(ValidationError):
        VerificationCheck(check_id="bad_chk", receipt_id=r1, kind="file_state")


def test_schema_version_compatibility_and_rejection() -> None:
    payload = _sample_receipt().model_dump()
    # Unknown optional fields within schema_version = 1 are ignored for forward compatibility.
    parsed = Receipt.model_validate({**payload, "future_optional_field": "ignored"})
    assert parsed.schema_version == 1

    # Readers reject any other schema_version.
    with pytest.raises(ValidationError):
        Receipt.model_validate({**payload, "schema_version": 2})

    # Invalid enum values are rejected.
    with pytest.raises(ValidationError):
        Receipt.model_validate({**payload, "effect_status": "bogus_status"})


def test_state_snapshot_enforces_depth_field_and_size_bounds() -> None:
    deep = {"a": {"b": {"c": {"d": {"e": 1}}}}}
    with pytest.raises(ValidationError, match="nesting depth"):
        StateSnapshot(kind="file", label="x", exists=True, summary="ok", fields=deep)

    too_many = {f"k{i}": i for i in range(33)}
    with pytest.raises(ValidationError, match="exceeds limit"):
        StateSnapshot(kind="file", label="x", exists=True, summary="ok", fields=too_many)

    oversized = {"blob": "x" * 5000}
    with pytest.raises(ValidationError, match="bytes"):
        StateSnapshot(kind="file", label="x", exists=True, summary="ok", fields=oversized)

    # bounded_snapshot safely truncates oversized structures and preserves sha256.
    snap = bounded_snapshot(
        kind="file",
        label="big.json",
        summary="Large snapshot stored externally",
        exists=True,
        fields=oversized,
    ).model_copy(update={"artifact_ref": "artifacts/big.json"})
    assert snap.truncated is True
    assert snap.fields is None
    assert snap.sha256 is not None and len(snap.sha256) == 64
    assert snap.artifact_ref == "artifacts/big.json"


def test_additive_migration_creates_tables_and_indexes_on_legacy_db(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_sessions.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            model TEXT,
            total_turns INTEGER DEFAULT 0,
            title TEXT
        );
        INSERT INTO sessions (id, started_at, model, title)
        VALUES ('legacy-1', '2026-01-01T00:00:00+00:00', 'old-model', 'Old chat');
        """
    )
    conn.commit()
    conn.close()

    store = SessionStore(db_path=str(db_path))
    try:
        tables = {
            row[0]
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert {"receipts", "verification_checks", "undo_tokens"} <= tables

        indexes = {
            row[0]
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert {
            "idx_receipts_session_created",
            "idx_receipts_turn",
            "idx_receipts_tool_created",
            "idx_receipts_effect_status",
            "idx_receipts_created_at",
        } <= indexes

        # Existing legacy rows stay intact.
        assert store.get_session("legacy-1") is not None
    finally:
        store._conn.close()


def test_receipt_round_trip_immutability_and_crash_recovery(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        sid = store.start_session(model="test-model")
        pending = _sample_receipt(session_id=sid, effect_status="pending")
        reserved = store.receipts.reserve_pending(pending)
        assert reserved.effect_status == "pending"

        # Trying to mutate immutable identity/policy fields fails closed.
        mutated = reserved.model_copy(update={"tool": "other_tool"})
        with pytest.raises(ReceiptImmutabilityError):
            store.receipts.update_receipt(mutated)

        # Completing status + result + after snapshot succeeds.
        completed = reserved.model_copy(
            update={
                "effect_status": "succeeded",
                "result": ActionResult(summary="Wrote 12 bytes to deploy.md"),
                "after": bounded_snapshot(
                    kind="file",
                    label="deploy.md",
                    exists=True,
                    summary="File exists (12 bytes).",
                    fields={"size_bytes": 12},
                ),
                "cost": CostRecord(model="test-model", input_tokens=10, output_tokens=5),
            }
        )
        saved = store.receipts.update_receipt(completed)
        loaded = store.receipts.get_receipt(saved.receipt_id)
        assert loaded is not None
        assert loaded.effect_status == "succeeded"
        assert loaded.after is not None and loaded.after.exists is True

        # Once recorded, `after` is also immutable.
        with pytest.raises(ReceiptImmutabilityError):
            store.receipts.update_receipt(
                loaded.model_copy(
                    update={
                        "after": bounded_snapshot(
                            kind="file", label="deploy.md", exists=False, summary="Tampered"
                        )
                    }
                )
            )

        # Crash recovery: an abandoned pending receipt becomes `unknown` on restart.
        orphaned = store.receipts.reserve_pending(
            _sample_receipt(session_id=sid, effect_status="pending")
        )
        reconciled_count = store.receipts.reconcile_orphaned_pending()
        assert reconciled_count == 1
        reloaded_orphan = store.receipts.get_receipt(orphaned.receipt_id)
        assert reloaded_orphan is not None
        assert reloaded_orphan.effect_status == "unknown"
        assert reloaded_orphan.result is not None
        assert "inspect" in reloaded_orphan.result.summary.lower()
    finally:
        store._conn.close()


def test_verification_check_aggregation_and_status_precedence(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        sid = store.start_session()
        rcpt = store.receipts.record_receipt(
            _sample_receipt(session_id=sid, effect_status="succeeded")
        )

        # Skipped required check leaves receipt verification pending.
        c1 = VerificationCheck(
            receipt_id=rcpt.receipt_id,
            kind="file_state",
            required=True,
            status="skipped",
        )
        assert store.receipts.save_check(c1).status == "pending"

        # Passing c1 flips status to passed.
        assert (
            store.receipts.save_check(c1.model_copy(update={"status": "passed"})).status == "passed"
        )

        # Adding an errored required check flips status to error.
        c2 = VerificationCheck(
            receipt_id=rcpt.receipt_id,
            kind="remote_readback",
            required=True,
            status="error",
            failure_code="missing_credentials",
            next_action="Reconnect integration and rerun verification.",
        )
        assert store.receipts.save_check(c2).status == "error"

        # A failed required check takes precedence over error and pass.
        c3 = VerificationCheck(
            receipt_id=rcpt.receipt_id,
            kind="content_contains",
            required=True,
            status="failed",
            expectation={"contains": "v2"},
            observation={"contains": "v1"},
            failure_code="content_mismatch",
            next_action="Inspect target file contents.",
        )
        summary = store.receipts.save_check(c3)
        assert summary.status == "failed"
        assert summary.required == 3
        assert summary.passed == 1
        assert summary.failed == 1
        assert summary.error == 1
        assert len(store.receipts.list_checks(rcpt.receipt_id)) == 3
    finally:
        store._conn.close()


def test_undo_token_single_use_concurrency_rotation_and_expiry(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        sid = store.start_session()
        base_time = datetime.datetime(2026, 6, 1, 12, 0, tzinfo=datetime.UTC)

        # Rotation invalidates old token; new token succeeds.
        r1 = store.receipts.record_receipt(
            _sample_receipt(session_id=sid, effect_status="succeeded")
        )
        _, old_secret = store.receipts.issue_undo_token(
            r1.receipt_id,
            "delete_created_file",
            preconditions={"sha256": "abc"},
            ttl_seconds=3600,
            now=base_time,
        )
        _, new_secret = store.receipts.rotate_undo_token(r1.receipt_id, now=base_time)

        ok_old, state_old, _ = store.receipts.consume_undo_token(
            r1.receipt_id, old_secret, now=base_time
        )
        assert (ok_old, state_old) == (False, "invalid")

        # Concurrent consumption: exactly one caller wins.
        def _attempt() -> bool:
            acquired, _, _ = store.receipts.consume_undo_token(
                r1.receipt_id, new_secret, now=base_time
            )
            return acquired

        with ThreadPoolExecutor(max_workers=4) as pool:
            winners = list(pool.map(lambda _: _attempt(), range(4)))
        assert winners.count(True) == 1

        # Expiry blocks consumption and marks token expired.
        r2 = store.receipts.record_receipt(
            _sample_receipt(session_id=sid, effect_status="succeeded")
        )
        _, exp_secret = store.receipts.issue_undo_token(
            r2.receipt_id,
            "restore_file",
            ttl_seconds=60,
            now=base_time,
        )
        after_expiry = base_time + datetime.timedelta(seconds=61)
        ok_exp, state_exp, _ = store.receipts.consume_undo_token(
            r2.receipt_id, exp_secret, now=after_expiry
        )
        assert (ok_exp, state_exp) == (False, "expired")
        reloaded = store.receipts.get_receipt(r2.receipt_id)
        assert reloaded is not None and reloaded.undo.status == "expired"
    finally:
        store._conn.close()


def test_secret_redaction_jsonl_export_and_session_delete_cascade(tmp_path: Path) -> None:
    secret = _synthetic_secret()
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    try:
        sid = store.start_session()
        rcpt = Receipt(
            session_id=sid,
            turn_id="bbbb0002",
            actor="agent",
            tool="send_webhook",
            operation="send",
            target=ActionTarget(
                kind="url",
                id="hook-1",
                label=f"Webhook with {secret}",
                canonical=f"https://user:{secret}@hooks.example/run?token={secret}&ok=1",
            ),
            reason=f"Notify using {secret}",
            input_hash=compute_input_hash({"api_key": secret}),
            policy=PolicyRecord(decision="needs_approval", summary="External webhook"),
            approval=ApprovalRecord(
                request_id="req-1",
                operation="send",
                tool="send_webhook",
                target="hooks.example",
                reason="Send alert",
                risk="medium",
                expires_at="2026-06-01T13:00:00+00:00",
                decision="approve",
                scope="once",
                rationale=f"Approved without {secret}",
            ),
            effect_status="failed",
            result=ActionResult(
                summary=f"Returned {secret}",
                error=ActionError(code="http_401", message=f"Bad key {secret}"),
            ),
            before=bounded_snapshot(
                kind="url",
                label="hook",
                exists=True,
                summary=f"Before {secret}",
                fields={"status": "ready", "password": "plain-password", "message_body": "private"},
            ),
            evidence=[
                EvidenceRef(
                    evidence_id="ev-1",
                    kind="url",
                    locator=f"https://hooks.example/log?api_key={secret}",
                    label=f"Log {secret}",
                )
            ],
        )
        stored = store.receipts.record_receipt(rcpt)
        token_rec, _raw = store.receipts.issue_undo_token(stored.receipt_id, "cancel_schedule")

        # Exported JSONL must not contain raw secret, sensitive field names, or undo token_hash.
        lines = list(store.receipts.export_jsonl(session_id=sid))
        assert len(lines) == 1
        raw_line = lines[0]
        assert secret not in raw_line
        assert "plain-password" not in raw_line
        assert "message_body" not in raw_line
        assert token_rec.token_hash not in raw_line
        exported = json.loads(raw_line)
        assert exported["target"]["canonical"] == "https://hooks.example/run?ok=1"
        assert exported["event_summary"] if "event_summary" in exported else True
        assert secret not in json.dumps(stored.event_summary())

        # Deleting the owning session removes its receipts, checks, and undo tokens (BB-1418).
        assert store.delete_session(sid) is True
        assert store.receipts.get_receipt(stored.receipt_id) is None

        # Missing receipt raises ReceiptStorageError on unknown update.
        with pytest.raises(ReceiptStorageError):
            store.receipts.update_receipt(stored)
    finally:
        store._conn.close()
