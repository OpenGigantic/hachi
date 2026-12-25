"""Frozen approval-scope and ADR-0011 action-receipt models for desktop sessions."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Protocol

from hachi.core.security import redact_secrets

_MAX_REASON_CHARS = 512
_REDACTION_VERSION = 1

DesktopReceiptActor = Literal["user", "agent", "routine", "channel", "system"]
DesktopPolicyDecision = Literal["allowed", "needs_approval", "denied"]
DesktopEffectStatus = Literal[
    "pending",
    "succeeded",
    "failed",
    "denied",
    "cancelled",
    "duplicate_suppressed",
    "unknown",
]
DesktopVerificationStatus = Literal["not_required", "pending", "passed", "failed", "error"]


class DesktopControlMode(StrEnum):
    """Opt-in desktop observation and action mode for local macOS sessions."""

    ACCESSIBILITY = "accessibility"
    VISION = "vision"
    HYBRID = "hybrid"


@dataclass(frozen=True, slots=True)
class DesktopApprovalScope:
    """Explicit per-session approval boundary for local desktop actions."""

    approved_owners: frozenset[str] = frozenset()
    approved_window_ids: frozenset[int] = frozenset()
    allow_full_display: bool = False
    allow_keyboard: bool = True
    allow_paste: bool = True
    require_confirm_for_risky: bool = False
    max_actions: int = 50

    def is_window_approved(self, *, owner: str, window_id: int) -> bool:
        """Return whether the given application window falls inside this scope."""
        if self.allow_full_display and not self.approved_owners and not self.approved_window_ids:
            return True
        if window_id in self.approved_window_ids:
            return True
        normalized = owner.strip().lower()
        return any(item.strip().lower() == normalized for item in self.approved_owners)


@dataclass(frozen=True, slots=True)
class DesktopReceiptTarget:
    """Redacted target descriptor embedded in an ADR-0011 desktop receipt."""

    kind: Literal["desktop_window", "desktop_display"]
    target_id: str
    label: str


@dataclass(frozen=True, slots=True)
class DesktopReceiptVerification:
    """Verification outcome summary embedded in an ADR-0011 desktop receipt."""

    status: DesktopVerificationStatus
    required: bool
    passed: int = 0
    failed: int = 0
    error: int = 0


@dataclass(frozen=True, slots=True)
class DesktopReceiptContext:
    """Session, turn, actor, and target metadata shared across receipt builds."""

    target: DesktopReceiptTarget
    session_id: str | None = None
    turn_id: str | None = None
    actor: DesktopReceiptActor = "agent"


@dataclass(frozen=True, slots=True)
class DesktopReceiptOutcome:
    """Policy decision, effect status, verification, and timing for one receipt."""

    policy_decision: DesktopPolicyDecision
    effect_status: DesktopEffectStatus
    verification: DesktopReceiptVerification
    error_code: str | None = None
    dispatch_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class DesktopActionReceipt:
    """Durable ADR-0011 receipt for one attempted side-effecting desktop action.

    Raw screenshots, typed strings, and pasted strings never enter this record.
    Only the SHA-256 hash of canonical redacted inputs and bounded redacted
    metadata are stored.
    """

    schema_version: int
    receipt_id: str
    created_at: str
    updated_at: str
    session_id: str | None
    turn_id: str | None
    actor: DesktopReceiptActor
    tool: str
    operation: str
    target: DesktopReceiptTarget
    reason: str
    input_hash: str
    policy_decision: DesktopPolicyDecision
    effect_status: DesktopEffectStatus
    verification: DesktopReceiptVerification
    error_code: str | None = None
    dispatch_ms: float = 0.0
    redaction_version: int = _REDACTION_VERSION


class ReceiptSink(Protocol):
    """Sink that records ADR-0011 desktop action receipts."""

    def record(self, receipt: DesktopActionReceipt) -> None:
        """Persist or append one completed action receipt."""


class InMemoryReceiptSink:
    """Simple synchronous receipt collector for local sessions and tests."""

    def __init__(self) -> None:
        self._receipts: list[DesktopActionReceipt] = []

    def record(self, receipt: DesktopActionReceipt) -> None:
        """Append one receipt to the in-memory list."""
        self._receipts.append(receipt)

    @property
    def receipts(self) -> tuple[DesktopActionReceipt, ...]:
        """Return all recorded receipts in submission order."""
        return tuple(self._receipts)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _redact_bounded(text: str, *, limit: int = _MAX_REASON_CHARS) -> str:
    redacted, _ = redact_secrets(text)
    cleaned = redacted.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def hash_canonical_input(fields: dict[str, object]) -> str:
    """Return the SHA-256 hex digest of a canonical JSON input payload."""
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_desktop_receipt(
    *,
    operation: str,
    reason: str,
    input_fields: dict[str, object],
    context: DesktopReceiptContext,
    outcome: DesktopReceiptOutcome,
) -> DesktopActionReceipt:
    """Build one redacted ADR-0011 desktop action receipt."""
    now = _utc_now_iso()
    redacted_target = DesktopReceiptTarget(
        kind=context.target.kind,
        target_id=context.target.target_id,
        label=_redact_bounded(context.target.label, limit=128),
    )
    return DesktopActionReceipt(
        schema_version=1,
        receipt_id=f"rcpt_{uuid.uuid4().hex}",
        created_at=now,
        updated_at=now,
        session_id=context.session_id,
        turn_id=context.turn_id,
        actor=context.actor,
        tool="desktop_vision",
        operation=operation,
        target=redacted_target,
        reason=_redact_bounded(reason),
        input_hash=hash_canonical_input(input_fields),
        policy_decision=outcome.policy_decision,
        effect_status=outcome.effect_status,
        verification=outcome.verification,
        error_code=outcome.error_code,
        dispatch_ms=outcome.dispatch_ms,
        redaction_version=_REDACTION_VERSION,
    )
