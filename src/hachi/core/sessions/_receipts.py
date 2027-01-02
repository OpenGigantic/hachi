"""SQLite persistence for ADR-0011 action receipts, verification checks, and undo tokens."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any, Literal

from hachi.core.sessions._receipt_models import (
    ActionResult,
    EffectStatus,
    Receipt,
    UndoStrategy,
    UndoTokenRecord,
    UndoTokenState,
    VerificationCheck,
    VerificationStatus,
    VerificationSummary,
)
from hachi.core.sessions._receipt_redaction import (
    DEFAULT_UNDO_TTL_SECONDS,
    ReceiptImmutabilityError,
    ReceiptStorageError,
    utc_now_iso,
)
from hachi.core.sessions._receipt_undo import UndoTokenStore

if TYPE_CHECKING:
    import datetime
    from collections.abc import Iterator

    from hachi.core.sessions._open import ConnectionLock

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS receipts (
    id                  TEXT PRIMARY KEY,
    session_id          TEXT,
    turn_id             TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    effect_status       TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    undo_status         TEXT NOT NULL,
    tool                TEXT NOT NULL,
    operation           TEXT NOT NULL,
    payload_json        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_receipts_session_created
    ON receipts(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_receipts_turn
    ON receipts(turn_id);
CREATE INDEX IF NOT EXISTS idx_receipts_tool_created
    ON receipts(tool, created_at);
CREATE INDEX IF NOT EXISTS idx_receipts_effect_status
    ON receipts(effect_status);
CREATE INDEX IF NOT EXISTS idx_receipts_created_at
    ON receipts(created_at);

CREATE TABLE IF NOT EXISTS verification_checks (
    check_id     TEXT PRIMARY KEY,
    receipt_id   TEXT NOT NULL,
    pack_id      TEXT,
    check_name   TEXT,
    kind         TEXT NOT NULL,
    required     INTEGER NOT NULL DEFAULT 1,
    status       TEXT NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 0,
    started_at   TEXT,
    completed_at TEXT,
    payload_json TEXT NOT NULL,
    FOREIGN KEY (receipt_id) REFERENCES receipts(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_verification_checks_receipt
    ON verification_checks(receipt_id);

CREATE TABLE IF NOT EXISTS undo_tokens (
    undo_token_id      TEXT PRIMARY KEY,
    receipt_id         TEXT NOT NULL UNIQUE,
    token_hash         TEXT NOT NULL,
    strategy           TEXT NOT NULL,
    state              TEXT NOT NULL,
    expires_at         TEXT NOT NULL,
    preconditions_json TEXT NOT NULL,
    attempts           INTEGER NOT NULL DEFAULT 0,
    created_at         TEXT NOT NULL,
    consumed_at        TEXT,
    result_receipt_id  TEXT,
    reason             TEXT,
    FOREIGN KEY (receipt_id) REFERENCES receipts(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_undo_tokens_receipt
    ON undo_tokens(receipt_id);

CREATE TRIGGER IF NOT EXISTS receipts_session_removed
AFTER DELETE ON sessions
BEGIN
    DELETE FROM verification_checks
    WHERE receipt_id IN (SELECT id FROM receipts WHERE session_id = old.id);
    DELETE FROM undo_tokens
    WHERE receipt_id IN (SELECT id FROM receipts WHERE session_id = old.id);
    DELETE FROM receipts WHERE session_id = old.id;
END;
"""

_IMMUTABLE_FIELDS = (
    "schema_version",
    "receipt_id",
    "created_at",
    "session_id",
    "turn_id",
    "run_id",
    "job_id",
    "trace_id",
    "parent_receipt_id",
    "duplicate_of_receipt_id",
    "undo_of_receipt_id",
    "actor",
    "tool",
    "operation",
    "target",
    "input_hash",
    "idempotency_key",
    "policy",
    "approval",
    "before",
)


def aggregate_verification(checks: list[VerificationCheck]) -> VerificationSummary:
    """Aggregate linked checks into the receipt's ADR-0011 :class:`VerificationSummary`."""
    if not checks:
        return VerificationSummary(status="not_required")

    required_checks = [c for c in checks if c.required]
    passed = sum(1 for c in checks if c.status == "passed")
    failed = sum(1 for c in checks if c.status == "failed")
    errored = sum(1 for c in checks if c.status == "error")
    check_ids = [c.check_id for c in checks]

    if not required_checks:
        status: VerificationStatus = "not_required"
    elif any(c.status == "failed" for c in required_checks):
        status = "failed"
    elif any(c.status == "error" for c in required_checks):
        status = "error"
    elif all(c.status == "passed" for c in required_checks):
        status = "passed"
    else:
        status = "pending"

    return VerificationSummary(
        status=status,
        required=len(required_checks),
        passed=passed,
        failed=failed,
        error=errored,
        check_ids=check_ids,
    )


class ReceiptStore:
    """Additive SQLite store for action receipts, verification checks, and undo tokens."""

    def __init__(self, conn: sqlite3.Connection, lock: ConnectionLock) -> None:
        """Create the receipt tables and indexes on an open ``sessions.db`` connection."""
        self._conn = conn
        self._lock = lock
        with self._lock:
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.commit()
        self._undo = UndoTokenStore(conn, lock)

    def _insert_locked(self, receipt: Receipt) -> Receipt:
        validated = receipt.redacted_copy()
        payload = validated.model_dump_json()
        try:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO receipts ("
                    "id, session_id, turn_id, created_at, updated_at, "
                    "effect_status, verification_status, undo_status, "
                    "tool, operation, payload_json"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        validated.receipt_id,
                        validated.session_id,
                        validated.turn_id,
                        validated.created_at,
                        validated.updated_at,
                        validated.effect_status,
                        validated.verification.status,
                        validated.undo.status,
                        validated.tool,
                        validated.operation,
                        payload,
                    ),
                )
        except sqlite3.Error as exc:
            raise ReceiptStorageError(f"Failed to persist receipt {validated.receipt_id}") from exc
        return validated

    def _write_update_locked(self, receipt: Receipt) -> Receipt:
        validated = receipt.redacted_copy()
        payload = validated.model_dump_json()
        try:
            with self._conn:
                self._conn.execute(
                    "UPDATE receipts SET "
                    "updated_at = ?, effect_status = ?, verification_status = ?, "
                    "undo_status = ?, payload_json = ? "
                    "WHERE id = ?",
                    (
                        validated.updated_at,
                        validated.effect_status,
                        validated.verification.status,
                        validated.undo.status,
                        payload,
                        validated.receipt_id,
                    ),
                )
        except sqlite3.Error as exc:
            raise ReceiptStorageError(f"Failed to update receipt {validated.receipt_id}") from exc
        return validated

    def _get_locked(self, receipt_id: str) -> Receipt | None:
        row = self._conn.execute(
            "SELECT payload_json FROM receipts WHERE id = ?", (receipt_id,)
        ).fetchone()
        if row is None:
            return None
        return Receipt.model_validate_json(str(row["payload_json"]))

    def reserve_pending(self, receipt: Receipt) -> Receipt:
        """Commit a ``pending`` receipt before dispatching a side-effecting tool."""
        if receipt.effect_status != "pending":
            raise ValueError("reserve_pending requires effect_status='pending'.")
        with self._lock:
            return self._insert_locked(receipt)

    def record_receipt(self, receipt: Receipt) -> Receipt:
        """Commit a receipt directly (for denied, cancelled, or duplicate-suppressed actions)."""
        with self._lock:
            return self._insert_locked(receipt)

    def update_receipt(self, receipt: Receipt) -> Receipt:
        """Update status, result, after snapshot, verification, or undo fields on a receipt."""
        with self._lock:
            existing = self._get_locked(receipt.receipt_id)
            if existing is None:
                raise ReceiptStorageError(f"Receipt {receipt.receipt_id!r} does not exist.")
            for field_name in _IMMUTABLE_FIELDS:
                if getattr(existing, field_name) != getattr(receipt, field_name):
                    raise ReceiptImmutabilityError(
                        f"Receipt field {field_name!r} cannot be modified after insert."
                    )
            if existing.after is not None and receipt.after != existing.after:
                raise ReceiptImmutabilityError(
                    "Receipt field 'after' cannot be modified once recorded."
                )
            updated = receipt.model_copy(update={"updated_at": utc_now_iso()})
            return self._write_update_locked(updated)

    def reconcile_orphaned_pending(
        self,
        *,
        summary: str = (
            "Process stopped while action was pending; inspect the target before retrying."
        ),
    ) -> int:
        """Transition all ``pending`` receipts to ``unknown`` during startup recovery."""
        now = utc_now_iso()
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM receipts WHERE effect_status = 'pending'"
            ).fetchall()
            if not rows:
                return 0
            updated_rows: list[tuple[str, str, str, str]] = []
            for row in rows:
                current = Receipt.model_validate_json(str(row["payload_json"]))
                reconciled = current.model_copy(
                    update={
                        "effect_status": "unknown",
                        "updated_at": now,
                        "result": current.result or ActionResult(summary=summary),
                    }
                ).redacted_copy()
                updated_rows.append(
                    (
                        reconciled.updated_at,
                        reconciled.effect_status,
                        reconciled.model_dump_json(),
                        reconciled.receipt_id,
                    )
                )
            with self._conn:
                self._conn.executemany(
                    "UPDATE receipts SET updated_at = ?, effect_status = ?, payload_json = ? "
                    "WHERE id = ?",
                    updated_rows,
                )
            return len(updated_rows)

    def get_receipt(self, receipt_id: str) -> Receipt | None:
        """Return a validated :class:`Receipt` by id, or None if not found."""
        with self._lock:
            return self._get_locked(receipt_id)

    def list_receipts(
        self,
        *,
        session_id: str | None = None,
        turn_id: str | None = None,
        tool: str | None = None,
        effect_status: EffectStatus | None = None,
        limit: int = 100,
    ) -> list[Receipt]:
        """Query receipts newest-first with optional filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if turn_id is not None:
            clauses.append("turn_id = ?")
            params.append(turn_id)
        if tool is not None:
            clauses.append("tool = ?")
            params.append(tool)
        if effect_status is not None:
            clauses.append("effect_status = ?")
            params.append(effect_status)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        bounded_limit = max(1, min(int(limit), 1000))
        params.append(bounded_limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT payload_json FROM receipts {where} ORDER BY created_at DESC LIMIT ?",  # noqa: S608
                params,
            ).fetchall()
        return [Receipt.model_validate_json(str(row["payload_json"])) for row in rows]

    def save_check(self, check: VerificationCheck) -> VerificationSummary:
        """Persist a verification check and update the owning receipt's verification summary."""
        with self._lock:
            existing = self._get_locked(check.receipt_id)
            if existing is None:
                raise ReceiptStorageError(
                    f"Cannot save check for unknown receipt {check.receipt_id!r}."
                )
            with self._conn:
                self._conn.execute(
                    "INSERT INTO verification_checks ("
                    "check_id, receipt_id, pack_id, check_name, kind, required, "
                    "status, attempts, started_at, completed_at, payload_json"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(check_id) DO UPDATE SET "
                    "status = excluded.status, attempts = excluded.attempts, "
                    "started_at = excluded.started_at, completed_at = excluded.completed_at, "
                    "payload_json = excluded.payload_json",
                    (
                        check.check_id,
                        check.receipt_id,
                        check.pack_id,
                        check.check_name,
                        check.kind,
                        1 if check.required else 0,
                        check.status,
                        check.attempts,
                        check.started_at,
                        check.completed_at,
                        check.model_dump_json(),
                    ),
                )
                checks = self._list_checks_locked(check.receipt_id)
                summary = aggregate_verification(checks)
                updated = existing.model_copy(
                    update={"verification": summary, "updated_at": utc_now_iso()}
                ).redacted_copy()
                self._conn.execute(
                    "UPDATE receipts SET updated_at = ?, verification_status = ?, payload_json = ? "
                    "WHERE id = ?",
                    (
                        updated.updated_at,
                        summary.status,
                        updated.model_dump_json(),
                        updated.receipt_id,
                    ),
                )
        return summary

    def _list_checks_locked(self, receipt_id: str) -> list[VerificationCheck]:
        rows = self._conn.execute(
            "SELECT payload_json FROM verification_checks WHERE receipt_id = ? ORDER BY rowid ASC",
            (receipt_id,),
        ).fetchall()
        return [VerificationCheck.model_validate_json(str(row["payload_json"])) for row in rows]

    def list_checks(self, receipt_id: str) -> list[VerificationCheck]:
        """Return all verification checks recorded for *receipt_id*."""
        with self._lock:
            return self._list_checks_locked(receipt_id)

    def issue_undo_token(
        self,
        receipt_id: str,
        strategy: UndoStrategy,
        *,
        preconditions: dict[str, Any] | None = None,
        ttl_seconds: int = DEFAULT_UNDO_TTL_SECONDS,
        now: datetime.datetime | None = None,
    ) -> tuple[UndoTokenRecord, str]:
        """Create a single-use undo token for *receipt_id* and return ``(record, raw_token)``."""
        return self._undo.issue(
            receipt_id,
            strategy,
            preconditions=preconditions,
            ttl_seconds=ttl_seconds,
            now=now,
        )

    def rotate_undo_token(
        self,
        receipt_id: str,
        *,
        ttl_seconds: int | None = None,
        now: datetime.datetime | None = None,
    ) -> tuple[UndoTokenRecord, str]:
        """Rotate an ``available`` undo token, invalidating the prior secret."""
        return self._undo.rotate(receipt_id, ttl_seconds=ttl_seconds, now=now)

    def consume_undo_token(
        self,
        receipt_id: str,
        raw_token: str,
        *,
        now: datetime.datetime | None = None,
    ) -> tuple[bool, UndoTokenState | Literal["invalid"], UndoTokenRecord | None]:
        """Atomically transition an available undo token to ``in_progress``."""
        return self._undo.consume(receipt_id, raw_token, now=now)

    def finish_undo_token(
        self,
        undo_token_id: str,
        *,
        state: Literal["done", "failed", "conflict"],
        result_receipt_id: str | None = None,
        reason: str | None = None,
    ) -> UndoTokenRecord:
        """Record the terminal state of an ``in_progress`` undo attempt."""
        return self._undo.finish(
            undo_token_id,
            state=state,
            result_receipt_id=result_receipt_id,
            reason=reason,
        )

    def export_jsonl(
        self,
        *,
        session_id: str | None = None,
        limit: int = 1000,
    ) -> Iterator[str]:
        """Yield one re-redacted JSONL line per receipt with its linked checks."""
        receipts = self.list_receipts(session_id=session_id, limit=limit)
        for receipt in receipts:
            redacted = receipt.redacted_copy()
            checks = self.list_checks(redacted.receipt_id)
            record = redacted.model_dump(mode="json")
            record["verification_checks"] = [c.model_dump(mode="json") for c in checks]
            yield json.dumps(record, sort_keys=True, separators=(",", ":"))

    def delete_receipts_before(self, cutoff_iso: str) -> int:
        """Delete receipts (and linked checks and undo tokens) older than *cutoff_iso*."""
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "DELETE FROM verification_checks "
                    "WHERE receipt_id IN (SELECT id FROM receipts WHERE created_at < ?)",
                    (cutoff_iso,),
                )
                self._conn.execute(
                    "DELETE FROM undo_tokens "
                    "WHERE receipt_id IN (SELECT id FROM receipts WHERE created_at < ?)",
                    (cutoff_iso,),
                )
                cursor = self._conn.execute(
                    "DELETE FROM receipts WHERE created_at < ?",
                    (cutoff_iso,),
                )
            return int(cursor.rowcount)
