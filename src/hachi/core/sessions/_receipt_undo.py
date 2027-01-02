"""Single-use undo token persistence and atomic transitions for ADR-0011 receipts."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import secrets
from typing import TYPE_CHECKING, Any, Literal

from hachi.core.sessions._receipt_models import (
    Receipt,
    UndoStrategy,
    UndoSummary,
    UndoTokenRecord,
    UndoTokenState,
)
from hachi.core.sessions._receipt_redaction import (
    DEFAULT_UNDO_TTL_SECONDS,
    MAX_UNDO_TTL_SECONDS,
    ReceiptStorageError,
    new_undo_token_id,
    utc_now_iso,
)

if TYPE_CHECKING:
    import sqlite3

    from hachi.core.sessions._open import ConnectionLock


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _parse_iso(ts: str) -> datetime.datetime:
    dt = datetime.datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.UTC)
    return dt


class UndoTokenStore:
    """Atomic SQLite operations on ``undo_tokens`` and synchronized receipt undo summaries."""

    def __init__(self, conn: sqlite3.Connection, lock: ConnectionLock) -> None:
        self._conn = conn
        self._lock = lock

    def _get_receipt_locked(self, receipt_id: str) -> Receipt | None:
        row = self._conn.execute(
            "SELECT payload_json FROM receipts WHERE id = ?", (receipt_id,)
        ).fetchone()
        if row is None:
            return None
        return Receipt.model_validate_json(str(row["payload_json"]))

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> UndoTokenRecord:
        return UndoTokenRecord(
            undo_token_id=str(row["undo_token_id"]),
            receipt_id=str(row["receipt_id"]),
            token_hash=str(row["token_hash"]),
            strategy=row["strategy"],
            state=row["state"],
            expires_at=str(row["expires_at"]),
            preconditions=json.loads(str(row["preconditions_json"])),
            attempts=int(row["attempts"]),
            created_at=str(row["created_at"]),
            consumed_at=row["consumed_at"],
            result_receipt_id=row["result_receipt_id"],
            reason=row["reason"],
        )

    def _sync_receipt_undo_locked(
        self,
        receipt_id: str,
        *,
        status: UndoTokenState,
        result_receipt_id: str | None = None,
        reason: str | None = None,
    ) -> None:
        receipt = self._get_receipt_locked(receipt_id)
        if receipt is None:
            return
        updated_undo = receipt.undo.model_copy(
            update={
                "status": status,
                "result_receipt_id": result_receipt_id or receipt.undo.result_receipt_id,
                "reason": reason if reason is not None else receipt.undo.reason,
            }
        )
        updated = receipt.model_copy(
            update={"undo": updated_undo, "updated_at": utc_now_iso()}
        ).redacted_copy()
        self._conn.execute(
            "UPDATE receipts SET updated_at = ?, undo_status = ?, payload_json = ? WHERE id = ?",
            (updated.updated_at, status, updated.model_dump_json(), receipt_id),
        )

    def issue(
        self,
        receipt_id: str,
        strategy: UndoStrategy,
        *,
        preconditions: dict[str, Any] | None = None,
        ttl_seconds: int = DEFAULT_UNDO_TTL_SECONDS,
        now: datetime.datetime | None = None,
    ) -> tuple[UndoTokenRecord, str]:
        """Create a single-use undo token for *receipt_id* and return ``(record, raw_token)``."""
        bounded_ttl = max(1, min(int(ttl_seconds), MAX_UNDO_TTL_SECONDS))
        issued_at = now or datetime.datetime.now(datetime.UTC)
        expires_at = (issued_at + datetime.timedelta(seconds=bounded_ttl)).isoformat()
        raw_token = secrets.token_urlsafe(32)
        record = UndoTokenRecord(
            undo_token_id=new_undo_token_id(),
            receipt_id=receipt_id,
            token_hash=_hash_token(raw_token),
            strategy=strategy,
            state="available",
            expires_at=expires_at,
            preconditions=preconditions or {},
            created_at=issued_at.isoformat(),
        )
        with self._lock:
            existing = self._get_receipt_locked(receipt_id)
            if existing is None:
                raise ReceiptStorageError(f"Cannot issue undo token for unknown {receipt_id!r}.")
            with self._conn:
                self._conn.execute(
                    "INSERT INTO undo_tokens ("
                    "undo_token_id, receipt_id, token_hash, strategy, state, expires_at, "
                    "preconditions_json, attempts, created_at, consumed_at, result_receipt_id, "
                    "reason"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        record.undo_token_id,
                        record.receipt_id,
                        record.token_hash,
                        record.strategy,
                        record.state,
                        record.expires_at,
                        json.dumps(record.preconditions, sort_keys=True),
                        record.attempts,
                        record.created_at,
                        record.consumed_at,
                        record.result_receipt_id,
                        record.reason,
                    ),
                )
                undo_summary = UndoSummary(
                    status="available",
                    strategy=record.strategy,
                    expires_at=record.expires_at,
                    token_id=record.undo_token_id,
                )
                updated = existing.model_copy(
                    update={"undo": undo_summary, "updated_at": utc_now_iso()}
                ).redacted_copy()
                self._conn.execute(
                    "UPDATE receipts SET updated_at = ?, undo_status = ?, payload_json = ? "
                    "WHERE id = ?",
                    (
                        updated.updated_at,
                        undo_summary.status,
                        updated.model_dump_json(),
                        receipt_id,
                    ),
                )
        return record, raw_token

    def rotate(
        self,
        receipt_id: str,
        *,
        ttl_seconds: int | None = None,
        now: datetime.datetime | None = None,
    ) -> tuple[UndoTokenRecord, str]:
        """Rotate an ``available`` undo token, invalidating the prior secret."""
        rotated_at = now or datetime.datetime.now(datetime.UTC)
        new_raw = secrets.token_urlsafe(32)
        new_hash = _hash_token(new_raw)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM undo_tokens WHERE receipt_id = ?", (receipt_id,)
            ).fetchone()
            if row is None:
                raise ReceiptStorageError(f"No undo token exists for receipt {receipt_id!r}.")
            record = self._row_to_record(row)
            if record.state != "available":
                raise ReceiptStorageError(
                    f"Cannot rotate undo token in state {record.state!r} for {receipt_id!r}."
                )
            if rotated_at >= _parse_iso(record.expires_at):
                raise ReceiptStorageError(f"Undo token for {receipt_id!r} has already expired.")
            new_expires = record.expires_at
            if ttl_seconds is not None:
                bounded_ttl = max(1, min(int(ttl_seconds), MAX_UNDO_TTL_SECONDS))
                new_expires = (rotated_at + datetime.timedelta(seconds=bounded_ttl)).isoformat()
            with self._conn:
                cursor = self._conn.execute(
                    "UPDATE undo_tokens SET token_hash = ?, expires_at = ? "
                    "WHERE undo_token_id = ? AND state = 'available'",
                    (new_hash, new_expires, record.undo_token_id),
                )
                if cursor.rowcount != 1:
                    raise ReceiptStorageError("Undo token was consumed concurrently.")
                receipt = self._get_receipt_locked(receipt_id)
                if receipt is not None:
                    updated_undo = receipt.undo.model_copy(update={"expires_at": new_expires})
                    updated = receipt.model_copy(
                        update={"undo": updated_undo, "updated_at": utc_now_iso()}
                    ).redacted_copy()
                    self._conn.execute(
                        "UPDATE receipts SET updated_at = ?, payload_json = ? WHERE id = ?",
                        (updated.updated_at, updated.model_dump_json(), receipt_id),
                    )
            return record.model_copy(
                update={"token_hash": new_hash, "expires_at": new_expires}
            ), new_raw

    def consume(
        self,
        receipt_id: str,
        raw_token: str,
        *,
        now: datetime.datetime | None = None,
    ) -> tuple[bool, UndoTokenState | Literal["invalid"], UndoTokenRecord | None]:
        """Atomically transition an available undo token to ``in_progress``."""
        check_time = now or datetime.datetime.now(datetime.UTC)
        candidate_hash = _hash_token(raw_token)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM undo_tokens WHERE receipt_id = ?", (receipt_id,)
            ).fetchone()
            if row is None:
                return False, "invalid", None
            record = self._row_to_record(row)
            if not hmac.compare_digest(record.token_hash, candidate_hash):
                return False, "invalid", None
            if record.state != "available":
                return False, record.state, record
            if check_time >= _parse_iso(record.expires_at):
                with self._conn:
                    self._conn.execute(
                        "UPDATE undo_tokens SET state = 'expired', reason = 'Token expired' "
                        "WHERE undo_token_id = ? AND state = 'available'",
                        (record.undo_token_id,),
                    )
                    self._sync_receipt_undo_locked(
                        receipt_id, status="expired", reason="Token expired"
                    )
                expired = record.model_copy(update={"state": "expired", "reason": "Token expired"})
                return False, "expired", expired

            consumed_iso = check_time.isoformat()
            with self._conn:
                cursor = self._conn.execute(
                    "UPDATE undo_tokens "
                    "SET state = 'in_progress', attempts = attempts + 1, consumed_at = ? "
                    "WHERE undo_token_id = ? AND state = 'available'",
                    (consumed_iso, record.undo_token_id),
                )
                if cursor.rowcount != 1:
                    latest = self._conn.execute(
                        "SELECT * FROM undo_tokens WHERE undo_token_id = ?",
                        (record.undo_token_id,),
                    ).fetchone()
                    latest_rec = self._row_to_record(latest) if latest is not None else record
                    return False, latest_rec.state, latest_rec
                self._sync_receipt_undo_locked(receipt_id, status="in_progress")
            in_progress = record.model_copy(
                update={
                    "state": "in_progress",
                    "attempts": record.attempts + 1,
                    "consumed_at": consumed_iso,
                }
            )
            return True, "in_progress", in_progress

    def finish(
        self,
        undo_token_id: str,
        *,
        state: Literal["done", "failed", "conflict"],
        result_receipt_id: str | None = None,
        reason: str | None = None,
    ) -> UndoTokenRecord:
        """Record the terminal state of an ``in_progress`` undo attempt."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM undo_tokens WHERE undo_token_id = ?", (undo_token_id,)
            ).fetchone()
            if row is None:
                raise ReceiptStorageError(f"Undo token {undo_token_id!r} not found.")
            record = self._row_to_record(row)
            with self._conn:
                self._conn.execute(
                    "UPDATE undo_tokens SET state = ?, result_receipt_id = ?, reason = ? "
                    "WHERE undo_token_id = ?",
                    (state, result_receipt_id, reason, undo_token_id),
                )
                self._sync_receipt_undo_locked(
                    record.receipt_id,
                    status=state,
                    result_receipt_id=result_receipt_id,
                    reason=reason,
                )
            return record.model_copy(
                update={
                    "state": state,
                    "result_receipt_id": result_receipt_id,
                    "reason": reason,
                }
            )
