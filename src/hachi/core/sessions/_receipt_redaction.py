"""Redaction, bounding, identifier, and error primitives for ADR-0011 receipts."""

from __future__ import annotations

import datetime
import hashlib
import json
import uuid
from typing import Any, Final, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hachi.core.errors import HachiError
from hachi.core.security import redact_secrets, redact_structure

RECEIPT_SCHEMA_VERSION: Final[Literal[1]] = 1
RECEIPT_REDACTION_VERSION = 1

MAX_REASON_CHARS = 512
MAX_SUMMARY_CHARS = 512
MAX_SNAPSHOT_BYTES = 4096
MAX_SNAPSHOT_FIELDS = 32
MAX_SNAPSHOT_DEPTH = 4
MAX_RECEIPT_EVIDENCE = 16
MAX_CHECK_EVIDENCE = 8
MAX_CHECK_ATTEMPTS = 3
DEFAULT_UNDO_TTL_SECONDS = 86_400
MAX_UNDO_TTL_SECONDS = 7 * 86_400

_SENSITIVE_FIELD_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "auth",
        "authorization",
        "cookie",
        "cookies",
        "credential",
        "credentials",
        "email_body",
        "file_body",
        "message_body",
        "password",
        "private_key",
        "raw_body",
        "secret",
        "session_token",
        "token",
        "token_hash",
    }
)
_SENSITIVE_QUERY_KEYS = frozenset(
    {
        "access_token",
        "api_key",
        "apikey",
        "auth",
        "code",
        "key",
        "password",
        "secret",
        "sig",
        "signature",
        "token",
    }
)


class ReceiptStorageError(HachiError):
    """Raised when receipt persistence fails and a side-effecting action must be blocked."""


class ReceiptImmutabilityError(HachiError):
    """Raised when an update tries to mutate immutable receipt identity or audit fields."""


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.datetime.now(datetime.UTC).isoformat()


def new_receipt_id() -> str:
    """Generate a canonical ``rcpt_`` prefixed receipt identifier."""
    return f"rcpt_{uuid.uuid4().hex}"


def new_check_id() -> str:
    """Generate a canonical ``chk_`` prefixed verification check identifier."""
    return f"chk_{uuid.uuid4().hex}"


def new_undo_token_id() -> str:
    """Generate a canonical ``utok_`` prefixed undo token identifier."""
    return f"utok_{uuid.uuid4().hex}"


def scrub_text(value: str, *, max_chars: int | None = None) -> str:
    """Redact recognized secrets from *value* and optionally bound its character length."""
    cleaned, _ = redact_secrets(value)
    if max_chars is not None and len(cleaned) > max_chars:
        return cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def scrub_locator(value: str) -> str:
    """Redact credentials, URL userinfo, and secret query parameters from a locator."""
    stripped = value.strip()
    try:
        parsed = urlsplit(stripped)
    except ValueError:
        cleaned, _ = redact_secrets(stripped)
        return cleaned

    if parsed.scheme in {"http", "https"} and parsed.netloc:
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
        kept_query = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if k.lower() not in _SENSITIVE_QUERY_KEYS and redact_secrets(v)[1] == 0
        ]
        rebuilt = urlunsplit((parsed.scheme, netloc, parsed.path, urlencode(kept_query), ""))
        cleaned, _ = redact_secrets(rebuilt)
        return cleaned

    cleaned, _ = redact_secrets(stripped)
    return cleaned


def strip_sensitive_fields(value: object) -> object:
    """Recursively drop sensitive field keys and redact secret strings."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for raw_key, raw_val in value.items():
            key = str(raw_key)
            if key.lower() in _SENSITIVE_FIELD_NAMES:
                continue
            sanitized[key] = strip_sensitive_fields(raw_val)
        return sanitized
    if isinstance(value, list):
        return [strip_sensitive_fields(item) for item in value]
    if isinstance(value, tuple):
        return [strip_sensitive_fields(item) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    return value


def measure_nesting(value: object, depth: int = 0) -> tuple[int, int]:
    """Return ``(max_depth, dict_field_count)`` for a JSON-like structure."""
    if isinstance(value, dict):
        next_depth = depth + 1
        max_depth = next_depth
        count = len(value)
        for child in value.values():
            child_depth, child_count = measure_nesting(child, next_depth)
            max_depth = max(max_depth, child_depth)
            count += child_count
        return max_depth, count
    if isinstance(value, list):
        next_depth = depth + 1
        max_depth = next_depth
        count = 0
        for item in value:
            child_depth, child_count = measure_nesting(item, next_depth)
            max_depth = max(max_depth, child_depth)
            count += child_count
        return max_depth, count
    return depth, 0


def compute_input_hash(payload: object) -> str:
    """Compute a SHA-256 hex digest of canonical redacted input."""
    redacted = redact_structure(strip_sensitive_fields(payload))
    canonical = json.dumps(redacted, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_prefixed_id(value: str, prefix: str) -> str:
    """Ensure an identifier starts with ``prefix`` followed by non-empty characters."""
    if not value.startswith(prefix) or len(value) <= len(prefix):
        raise ValueError(f"Identifier must start with {prefix!r} and be non-empty.")
    return value


class StateSnapshot(BaseModel):
    """Redacted before/after state snapshot bounded to 4 KiB, 32 fields, and 4 nesting levels."""

    model_config = ConfigDict(extra="ignore")

    kind: str
    label: str
    captured_at: str = Field(default_factory=utc_now_iso)
    exists: bool
    summary: str
    sha256: str | None = None
    artifact_ref: str | None = None
    fields: dict[str, Any] | None = None
    truncated: bool = False

    @field_validator("label", "summary")
    @classmethod
    def _clean_summary(cls, value: str) -> str:
        return scrub_text(value, max_chars=MAX_SUMMARY_CHARS)

    @field_validator("artifact_ref")
    @classmethod
    def _clean_artifact_ref(cls, value: str | None) -> str | None:
        return scrub_locator(value) if value is not None else None

    @field_validator("fields")
    @classmethod
    def _validate_and_scrub_fields(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        scrubbed = strip_sensitive_fields(value)
        if not isinstance(scrubbed, dict):
            raise ValueError("StateSnapshot.fields must be an object.")
        depth, field_count = measure_nesting(scrubbed)
        if depth > MAX_SNAPSHOT_DEPTH:
            raise ValueError(
                f"StateSnapshot.fields nesting depth {depth} exceeds limit {MAX_SNAPSHOT_DEPTH}."
            )
        if field_count > MAX_SNAPSHOT_FIELDS:
            raise ValueError(
                f"StateSnapshot.fields count {field_count} exceeds limit {MAX_SNAPSHOT_FIELDS}."
            )
        return scrubbed

    @model_validator(mode="after")
    def _validate_byte_size(self) -> StateSnapshot:
        encoded = self.model_dump_json().encode("utf-8")
        if len(encoded) > MAX_SNAPSHOT_BYTES:
            raise ValueError(
                f"StateSnapshot canonical JSON size {len(encoded)} exceeds {MAX_SNAPSHOT_BYTES} "
                "bytes; store full state in an artifact and pass truncated=True."
            )
        return self


def bounded_snapshot(
    kind: str,
    label: str,
    summary: str,
    *,
    exists: bool = True,
    fields: dict[str, Any] | None = None,
) -> StateSnapshot:
    """Build a :class:`StateSnapshot`, setting ``truncated=True`` when *fields* exceed bounds."""
    if fields is None:
        return StateSnapshot(kind=kind, label=label, exists=exists, summary=summary)

    scrubbed = strip_sensitive_fields(fields)
    if not isinstance(scrubbed, dict):
        scrubbed = {}
    raw_json = json.dumps(scrubbed, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    digest = hashlib.sha256(raw_json).hexdigest()
    depth, field_count = measure_nesting(scrubbed)

    if (
        depth <= MAX_SNAPSHOT_DEPTH
        and field_count <= MAX_SNAPSHOT_FIELDS
        and len(raw_json) <= MAX_SNAPSHOT_BYTES - 512
    ):
        return StateSnapshot(
            kind=kind,
            label=label,
            exists=exists,
            summary=summary,
            sha256=digest,
            fields=scrubbed,
            truncated=False,
        )

    return StateSnapshot(
        kind=kind,
        label=label,
        exists=exists,
        summary=summary,
        sha256=digest,
        fields=None,
        truncated=True,
    )
