"""Pydantic v1 schema models for ADR-0011 action receipts, verification checks, and undo tokens."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hachi.core.sessions._receipt_redaction import (
    MAX_CHECK_ATTEMPTS,
    MAX_CHECK_EVIDENCE,
    MAX_REASON_CHARS,
    MAX_RECEIPT_EVIDENCE,
    MAX_SUMMARY_CHARS,
    RECEIPT_REDACTION_VERSION,
    RECEIPT_SCHEMA_VERSION,
    StateSnapshot,
    new_check_id,
    new_receipt_id,
    new_undo_token_id,
    scrub_locator,
    scrub_text,
    strip_sensitive_fields,
    utc_now_iso,
    validate_prefixed_id,
)

ReceiptActor = Literal["user", "agent", "routine", "channel", "system"]
PolicyDecision = Literal["allowed", "needs_approval", "denied"]
ApprovalDecisionValue = Literal["approve", "allow_once", "deny", "timeout"]
EffectStatus = Literal[
    "pending",
    "succeeded",
    "failed",
    "denied",
    "cancelled",
    "duplicate_suppressed",
    "unknown",
]
EvidenceKind = Literal[
    "file",
    "url",
    "message",
    "calendar_event",
    "schedule",
    "draft",
    "command",
    "log",
    "screenshot",
    "fixture",
]
VerificationStatus = Literal["not_required", "pending", "passed", "failed", "error"]
CheckKind = Literal[
    "file_state",
    "remote_readback",
    "schedule_state",
    "url_reachable",
    "content_contains",
    "fixture_assert",
]
CheckStatus = Literal["pending", "passed", "failed", "error", "skipped"]
UndoStatus = Literal[
    "unsupported",
    "available",
    "in_progress",
    "done",
    "failed",
    "expired",
    "conflict",
]
UndoStrategy = Literal[
    "restore_file",
    "delete_created_file",
    "move_file_back",
    "cancel_schedule",
    "remove_draft",
    "delete_created_event",
]
UndoTokenState = Literal["available", "in_progress", "done", "failed", "expired", "conflict"]


class ActionTarget(BaseModel):
    """Redacted target descriptor for a side-effecting action."""

    model_config = ConfigDict(extra="ignore")

    kind: str
    id: str
    label: str
    canonical: str | None = None

    @field_validator("kind", "id", "label")
    @classmethod
    def _clean_required(cls, value: str) -> str:
        return scrub_text(value)

    @field_validator("canonical")
    @classmethod
    def _clean_canonical(cls, value: str | None) -> str | None:
        return scrub_locator(value) if value is not None else None


class PolicyRecord(BaseModel):
    """Policy decision recorded for an attempted action."""

    model_config = ConfigDict(extra="ignore")

    decision: PolicyDecision
    summary: str
    rule: str | None = None
    tier: str | None = None

    @field_validator("summary")
    @classmethod
    def _clean_summary(cls, value: str) -> str:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS)

    @field_validator("rule", "tier")
    @classmethod
    def _clean_optional(cls, value: str | None) -> str | None:
        return scrub_text(value) if value is not None else None


class ApprovalRecord(BaseModel):
    """Approval request and decision metadata captured on a receipt."""

    model_config = ConfigDict(extra="ignore")

    request_id: str
    operation: str
    tool: str
    target: str
    reason: str
    risk: str
    expires_at: str
    decision: ApprovalDecisionValue
    scope: str
    decided_at: str | None = None
    rationale: str | None = None

    @field_validator("target", "reason")
    @classmethod
    def _clean_text(cls, value: str) -> str:
        return scrub_text(value, max_chars=MAX_REASON_CHARS)

    @field_validator("rationale")
    @classmethod
    def _clean_rationale(cls, value: str | None) -> str | None:
        return scrub_text(value, max_chars=MAX_REASON_CHARS) if value is not None else None


class ActionError(BaseModel):
    """Structured error recorded on a failed or denied action receipt."""

    model_config = ConfigDict(extra="ignore")

    code: str
    message: str
    retryable: bool = False
    next_action: str | None = None

    @field_validator("message")
    @classmethod
    def _clean_message(cls, value: str) -> str:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS)

    @field_validator("next_action")
    @classmethod
    def _clean_next_action(cls, value: str | None) -> str | None:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS) if value is not None else None


class ActionResult(BaseModel):
    """Bounded redacted summary of what the action returned."""

    model_config = ConfigDict(extra="ignore")

    summary: str
    error: ActionError | None = None

    @field_validator("summary")
    @classmethod
    def _clean_summary(cls, value: str) -> str:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS)


class EvidenceRef(BaseModel):
    """Redacted pointer to external or local proof captured for a receipt or check."""

    model_config = ConfigDict(extra="ignore")

    evidence_id: str
    kind: EvidenceKind
    locator: str
    label: str | None = None
    captured_at: str = Field(default_factory=utc_now_iso)
    sha256: str | None = None
    size_bytes: int | None = None
    verified: bool = False
    expires_at: str | None = None

    @field_validator("locator")
    @classmethod
    def _clean_locator(cls, value: str) -> str:
        return scrub_locator(value)

    @field_validator("label")
    @classmethod
    def _clean_label(cls, value: str | None) -> str | None:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS) if value is not None else None


class VerificationSummary(BaseModel):
    """Aggregated verification status stored on a receipt."""

    model_config = ConfigDict(extra="ignore")

    status: VerificationStatus = "not_required"
    required: int = 0
    passed: int = 0
    failed: int = 0
    error: int = 0
    check_ids: list[str] = Field(default_factory=list)


class CostRecord(BaseModel):
    """Token and USD cost attribution recorded for an action receipt."""

    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    modality: str = "text"
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0


class UndoSummary(BaseModel):
    """Public undo metadata stored on a receipt (never contains raw token or hash)."""

    model_config = ConfigDict(extra="ignore")

    status: UndoStatus = "unsupported"
    strategy: UndoStrategy | None = None
    expires_at: str | None = None
    token_id: str | None = None
    result_receipt_id: str | None = None
    reason: str | None = None

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS) if value is not None else None


class Receipt(BaseModel):
    """Canonical ADR-0011 action receipt (schema version 1)."""

    model_config = ConfigDict(extra="ignore")

    schema_version: Literal[1] = RECEIPT_SCHEMA_VERSION
    receipt_id: str = Field(default_factory=new_receipt_id)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    session_id: str | None = None
    turn_id: str | None = None
    run_id: str | None = None
    job_id: str | None = None
    trace_id: str | None = None
    parent_receipt_id: str | None = None
    duplicate_of_receipt_id: str | None = None
    undo_of_receipt_id: str | None = None
    actor: ReceiptActor
    tool: str
    operation: str
    target: ActionTarget
    reason: str
    input_hash: str
    idempotency_key: str | None = None
    policy: PolicyRecord
    approval: ApprovalRecord | None = None
    effect_status: EffectStatus
    result: ActionResult | None = None
    before: StateSnapshot | None = None
    after: StateSnapshot | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list)
    verification: VerificationSummary = Field(default_factory=VerificationSummary)
    cost: CostRecord | None = None
    undo: UndoSummary = Field(default_factory=UndoSummary)
    redaction_version: int = RECEIPT_REDACTION_VERSION

    @field_validator("receipt_id")
    @classmethod
    def _check_receipt_id(cls, value: str) -> str:
        return validate_prefixed_id(value, "rcpt_")

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str) -> str:
        return scrub_text(value, max_chars=MAX_REASON_CHARS)

    @field_validator("evidence")
    @classmethod
    def _check_evidence_count(cls, value: list[EvidenceRef]) -> list[EvidenceRef]:
        if len(value) > MAX_RECEIPT_EVIDENCE:
            raise ValueError(
                f"Receipt evidence count {len(value)} exceeds limit {MAX_RECEIPT_EVIDENCE}."
            )
        return value

    def redacted_copy(self) -> Receipt:
        """Re-validate and re-redact this receipt under the current redaction version."""
        data = self.model_dump(mode="python")
        data["redaction_version"] = RECEIPT_REDACTION_VERSION
        return Receipt.model_validate(data)

    def event_summary(self) -> dict[str, Any]:
        """Return the bounded, redacted summary payload for ``receipt.recorded`` events."""
        return {
            "receipt_id": self.receipt_id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "tool": self.tool,
            "target_label": self.target.label,
            "effect_status": self.effect_status,
            "verification_status": self.verification.status,
            "undo_status": self.undo.status,
        }


class VerificationCheck(BaseModel):
    """One read-only post-action verification check record linked to a receipt."""

    model_config = ConfigDict(extra="ignore")

    check_id: str = Field(default_factory=new_check_id)
    receipt_id: str
    pack_id: str | None = None
    check_name: str | None = None
    kind: CheckKind
    required: bool = True
    status: CheckStatus = "pending"
    attempts: int = Field(default=0, ge=0, le=MAX_CHECK_ATTEMPTS)
    started_at: str | None = None
    completed_at: str | None = None
    expectation: dict[str, Any] | str | None = None
    observation: dict[str, Any] | str | None = None
    failure_code: str | None = None
    next_action: str | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list)

    @field_validator("check_id")
    @classmethod
    def _check_id_prefix(cls, value: str) -> str:
        return validate_prefixed_id(value, "chk_")

    @field_validator("receipt_id")
    @classmethod
    def _receipt_id_prefix(cls, value: str) -> str:
        return validate_prefixed_id(value, "rcpt_")

    @field_validator("expectation", "observation")
    @classmethod
    def _scrub_comparison_value(
        cls, value: dict[str, Any] | str | None
    ) -> dict[str, Any] | str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return scrub_text(value, max_chars=MAX_SUMMARY_CHARS)
        cleaned = strip_sensitive_fields(value)
        return cleaned if isinstance(cleaned, dict) else {}

    @field_validator("next_action")
    @classmethod
    def _clean_next_action(cls, value: str | None) -> str | None:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS) if value is not None else None

    @field_validator("evidence")
    @classmethod
    def _check_evidence_count(cls, value: list[EvidenceRef]) -> list[EvidenceRef]:
        if len(value) > MAX_CHECK_EVIDENCE:
            raise ValueError(
                f"VerificationCheck evidence count {len(value)} exceeds limit {MAX_CHECK_EVIDENCE}."
            )
        return value


class UndoTokenRecord(BaseModel):
    """Stored single-use undo capability record (stores only SHA-256 token hash)."""

    model_config = ConfigDict(extra="ignore")

    undo_token_id: str = Field(default_factory=new_undo_token_id)
    receipt_id: str
    token_hash: str
    strategy: UndoStrategy
    state: UndoTokenState = "available"
    expires_at: str
    preconditions: dict[str, Any] = Field(default_factory=dict)
    attempts: int = Field(default=0, ge=0)
    created_at: str = Field(default_factory=utc_now_iso)
    consumed_at: str | None = None
    result_receipt_id: str | None = None
    reason: str | None = None

    @field_validator("undo_token_id")
    @classmethod
    def _check_token_id_prefix(cls, value: str) -> str:
        return validate_prefixed_id(value, "utok_")

    @field_validator("receipt_id")
    @classmethod
    def _check_receipt_id_prefix(cls, value: str) -> str:
        return validate_prefixed_id(value, "rcpt_")

    @field_validator("preconditions")
    @classmethod
    def _scrub_preconditions(cls, value: dict[str, Any]) -> dict[str, Any]:
        cleaned = strip_sensitive_fields(value)
        return cleaned if isinstance(cleaned, dict) else {}

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS) if value is not None else None
