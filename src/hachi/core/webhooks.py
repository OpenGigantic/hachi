"""Signed inbound webhook trigger storage, HMAC verification, and replay protection."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from hachi.core.config import get_hachi_paths
from hachi.core.errors import HachiError
from hachi.core.security import create_default_secret_store

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from hachi.core.security import SecretStore

WebhookActionKind = Literal["skill", "wake_event", "wake_run"]

WEBHOOK_SIGNATURE_HEADER = "X-Hachi-Signature"
WEBHOOK_TIMESTAMP_HEADER = "X-Hachi-Timestamp"
WEBHOOK_DELIVERY_HEADER = "X-Hachi-Delivery-Id"

DEFAULT_MAX_SKEW_SECONDS = 300
MAX_WEBHOOK_BODY_BYTES = 256 * 1024
MAX_REPLAY_ENTRIES = 10_000

_TRIGGER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_DELIVERY_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SIGNATURE_PREFIX = "sha256="
_KEY_NAMESPACE = "webhook_trigger:"
_VALID_ACTIONS = frozenset({"skill", "wake_event", "wake_run"})


class WebhookError(HachiError):
    """Base error for inbound webhook configuration and delivery."""

    def __init__(
        self,
        detail: str = "",
        *,
        code: str = "webhook.error",
        http_status: int = 400,
    ) -> None:
        super().__init__(detail, code=code, http_status=http_status)


class WebhookNotFoundError(WebhookError):
    """Raised when a webhook trigger does not exist or is disabled."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="webhook.not_found", http_status=404)


class WebhookValidationError(WebhookError):
    """Raised when a webhook trigger definition or payload is invalid."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="webhook.invalid_request", http_status=400)


class WebhookSignatureError(WebhookError):
    """Raised when HMAC signature or timestamp verification fails."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="webhook.signature_invalid", http_status=401)


class WebhookReplayError(WebhookError):
    """Raised when a webhook delivery identifier is replayed inside the window."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="webhook.replay_detected", http_status=409)


class WebhookRateLimitError(WebhookError):
    """Raised when an inbound webhook exceeds its per-trigger rate limit."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="webhook.rate_limited", http_status=429)


class WebhookPayloadTooLargeError(WebhookError):
    """Raised when an inbound webhook body exceeds the configured byte cap."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="webhook.payload_too_large", http_status=413)


class WebhookConflictError(WebhookError):
    """Raised when a trigger already exists or a target run is not waiting."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="webhook.conflict", http_status=409)


@dataclass(frozen=True)
class WebhookTrigger:
    """Registered inbound webhook trigger metadata (never stores the raw secret)."""

    trigger_id: str
    name: str
    action_kind: WebhookActionKind
    skill_id: str | None = None
    event_name: str | None = None
    run_id: str | None = None
    prompt_template: str | None = None
    enabled: bool = True
    created_at: str = ""

    def to_record(self) -> dict[str, Any]:
        """Serialize trigger metadata to a JSON-safe mapping."""
        return {
            "trigger_id": self.trigger_id,
            "name": self.name,
            "action_kind": self.action_kind,
            "skill_id": self.skill_id,
            "event_name": self.event_name,
            "run_id": self.run_id,
            "prompt_template": self.prompt_template,
            "enabled": self.enabled,
            "created_at": self.created_at,
        }

    @classmethod
    def from_record(cls, raw: dict[str, Any]) -> WebhookTrigger:
        """Deserialize a trigger from a stored JSON record."""
        action = str(raw.get("action_kind", ""))
        if action not in _VALID_ACTIONS:
            raise WebhookValidationError(f"Unknown webhook action kind: {action!r}")
        action_kind: WebhookActionKind = action  # type: ignore[assignment]
        return cls(
            trigger_id=str(raw["trigger_id"]),
            name=str(raw.get("name") or raw["trigger_id"]),
            action_kind=action_kind,
            skill_id=raw.get("skill_id"),
            event_name=raw.get("event_name"),
            run_id=raw.get("run_id"),
            prompt_template=raw.get("prompt_template"),
            enabled=bool(raw.get("enabled", True)),
            created_at=str(raw.get("created_at", "")),
        )


@dataclass(frozen=True)
class VerifiedWebhookDelivery:
    """An authenticated, replay-checked inbound webhook delivery."""

    trigger_id: str
    delivery_id: str
    timestamp: int
    payload: dict[str, Any]
    raw_body_sha256: str


def validate_trigger_fields(trigger: WebhookTrigger) -> None:
    """Validate trigger identifier and action-specific routing fields."""
    if not _TRIGGER_ID_RE.match(trigger.trigger_id):
        raise WebhookValidationError(
            "trigger_id must match ^[a-z0-9][a-z0-9._-]{0,63}$ (lowercase slug)."
        )
    if not trigger.name.strip():
        raise WebhookValidationError("name must be a non-empty string.")
    if trigger.action_kind == "skill" and not (
        (trigger.skill_id and trigger.skill_id.strip())
        or (trigger.prompt_template and trigger.prompt_template.strip())
    ):
        raise WebhookValidationError(
            "skill triggers require a non-empty skill_id or prompt_template."
        )
    if trigger.action_kind == "wake_event" and not (
        trigger.event_name and trigger.event_name.strip()
    ):
        raise WebhookValidationError("wake_event triggers require a non-empty event_name.")


def compute_webhook_signature(
    secret: str, timestamp: int, delivery_id: str, raw_body: bytes
) -> str:
    """Compute the ``sha256=<hex>`` HMAC signature binding timestamp, delivery id, and body."""
    signed_bytes = f"{timestamp}.{delivery_id}.".encode() + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_bytes, hashlib.sha256).hexdigest()
    return f"{_SIGNATURE_PREFIX}{digest}"


class WebhookReplayCache:
    """Bounded thread-safe TTL cache that rejects duplicate webhook delivery ids."""

    def __init__(
        self,
        *,
        ttl_seconds: int = DEFAULT_MAX_SKEW_SECONDS * 2,
        max_entries: int = MAX_REPLAY_ENTRIES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._seen: dict[tuple[str, str], float] = {}

    def record_or_reject(self, trigger_id: str, delivery_id: str) -> None:
        """Record ``(trigger_id, delivery_id)`` or raise ``WebhookReplayError`` if seen."""
        now = self._clock()
        key = (trigger_id, delivery_id)
        with self._lock:
            self._evict_expired(now)
            if key in self._seen:
                raise WebhookReplayError(
                    f"Delivery {delivery_id!r} for trigger {trigger_id!r} was already processed."
                )
            if len(self._seen) >= self._max_entries:
                oldest_key = min(self._seen, key=lambda item: self._seen[item])
                del self._seen[oldest_key]
            self._seen[key] = now

    def _evict_expired(self, now: float) -> None:
        cutoff = now - self._ttl_seconds
        expired = [key for key, seen_at in self._seen.items() if seen_at < cutoff]
        for key in expired:
            del self._seen[key]


class WebhookTriggerStore:
    """Persist webhook trigger definitions on disk and signing secrets in the secret store."""

    def __init__(
        self,
        storage_path: Path | None = None,
        secret_store: SecretStore | None = None,
    ) -> None:
        self._path = storage_path or (get_hachi_paths().data_dir / "webhook_triggers.json")
        self._secret_store = secret_store
        self._lock = threading.Lock()

    def _secrets(self) -> SecretStore:
        if self._secret_store is None:
            self._secret_store = create_default_secret_store()
        return self._secret_store

    def _secret_key(self, trigger_id: str) -> str:
        return f"{_KEY_NAMESPACE}{trigger_id}"

    def _load_all_unlocked(self) -> dict[str, WebhookTrigger]:
        if not self._path.is_file():
            return {}
        raw_text = self._path.read_text(encoding="utf-8")
        if not raw_text.strip():
            return {}
        data = json.loads(raw_text)
        if not isinstance(data, dict):
            return {}
        triggers: dict[str, WebhookTrigger] = {}
        for item in data.get("triggers", []):
            if isinstance(item, dict) and "trigger_id" in item:
                trigger = WebhookTrigger.from_record(item)
                triggers[trigger.trigger_id] = trigger
        return triggers

    def _save_all_unlocked(self, triggers: dict[str, WebhookTrigger]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "triggers": [
                t.to_record() for t in sorted(triggers.values(), key=lambda x: x.trigger_id)
            ],
        }
        tmp_path = self._path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            tmp_path.chmod(0o600)
        tmp_path.replace(self._path)

    def list_triggers(self) -> list[WebhookTrigger]:
        """Return all registered webhook triggers sorted by identifier."""
        with self._lock:
            return sorted(self._load_all_unlocked().values(), key=lambda item: item.trigger_id)

    def get_trigger(self, trigger_id: str) -> WebhookTrigger | None:
        """Return a registered trigger by id, or None if not found."""
        with self._lock:
            return self._load_all_unlocked().get(trigger_id)

    def create_trigger(self, trigger: WebhookTrigger) -> tuple[WebhookTrigger, str]:
        """Create a new trigger, store its generated HMAC secret, and return both."""
        validate_trigger_fields(trigger)
        with self._lock:
            triggers = self._load_all_unlocked()
            if trigger.trigger_id in triggers:
                raise WebhookConflictError(
                    f"Webhook trigger {trigger.trigger_id!r} already exists."
                )
            stored = WebhookTrigger(
                trigger_id=trigger.trigger_id,
                name=trigger.name.strip(),
                action_kind=trigger.action_kind,
                skill_id=trigger.skill_id.strip() if trigger.skill_id else None,
                event_name=trigger.event_name.strip() if trigger.event_name else None,
                run_id=trigger.run_id.strip() if trigger.run_id else None,
                prompt_template=trigger.prompt_template,
                enabled=trigger.enabled,
                created_at=trigger.created_at or datetime.now(UTC).isoformat(),
            )
            signing_secret = secrets.token_hex(32)
            self._secrets().set(
                self._secret_key(stored.trigger_id),
                signing_secret,
                metadata={
                    "name": self._secret_key(stored.trigger_id),
                    "labels": {"source": "webhook"},
                },
            )
            triggers[stored.trigger_id] = stored
            self._save_all_unlocked(triggers)
            return stored, signing_secret

    def rotate_secret(self, trigger_id: str) -> str:
        """Generate and store a new HMAC secret for an existing trigger."""
        with self._lock:
            triggers = self._load_all_unlocked()
            if trigger_id not in triggers:
                raise WebhookNotFoundError(f"Webhook trigger {trigger_id!r} not found.")
            signing_secret = secrets.token_hex(32)
            self._secrets().set(
                self._secret_key(trigger_id),
                signing_secret,
                metadata={"name": self._secret_key(trigger_id), "labels": {"source": "webhook"}},
            )
            return signing_secret

    def delete_trigger(self, trigger_id: str) -> bool:
        """Delete a trigger and remove its signing secret from the secret store."""
        with self._lock:
            triggers = self._load_all_unlocked()
            if trigger_id not in triggers:
                raise WebhookNotFoundError(f"Webhook trigger {trigger_id!r} not found.")
            del triggers[trigger_id]
            self._save_all_unlocked(triggers)
            self._secrets().delete(self._secret_key(trigger_id))
            return True

    def get_secret(self, trigger_id: str) -> str | None:
        """Return the stored HMAC signing secret for ``trigger_id``, or None."""
        return self._secrets().get(self._secret_key(trigger_id))


@dataclass(frozen=True)
class WebhookVerificationConfig:
    """Parameters controlling inbound webhook signature and replay verification."""

    max_skew_seconds: int = DEFAULT_MAX_SKEW_SECONDS
    max_body_bytes: int = MAX_WEBHOOK_BODY_BYTES
    clock: Callable[[], float] | None = None


class WebhookVerifier:
    """Authenticate inbound webhook deliveries with HMAC-SHA256 and replay protection."""

    def __init__(
        self,
        trigger_store: WebhookTriggerStore,
        replay_cache: WebhookReplayCache,
        config: WebhookVerificationConfig | None = None,
    ) -> None:
        self._trigger_store = trigger_store
        self._replay_cache = replay_cache
        self._config = config or WebhookVerificationConfig()

    def verify(
        self,
        trigger_id: str,
        headers: dict[str, str],
        raw_body: bytes,
    ) -> tuple[WebhookTrigger, VerifiedWebhookDelivery]:
        """Verify signature, timestamp freshness, body size, and replay uniqueness."""
        cfg = self._config
        if len(raw_body) > cfg.max_body_bytes:
            raise WebhookPayloadTooLargeError(
                f"Webhook payload exceeds maximum size of {cfg.max_body_bytes} bytes."
            )

        trigger = self._trigger_store.get_trigger(trigger_id)
        if trigger is None or not trigger.enabled:
            raise WebhookNotFoundError(f"Webhook trigger {trigger_id!r} not found.")

        secret = self._trigger_store.get_secret(trigger_id)
        if not secret:
            raise WebhookSignatureError(f"Signing secret is not configured for {trigger_id!r}.")

        timestamp, delivery_id, signature = _parse_signature_headers(headers)
        now = (cfg.clock or time.time)()
        if abs(now - timestamp) > cfg.max_skew_seconds:
            raise WebhookSignatureError(
                "Webhook timestamp is outside the allowed clock skew window."
            )

        expected = compute_webhook_signature(secret, timestamp, delivery_id, raw_body)
        if not signature.startswith(_SIGNATURE_PREFIX) or not hmac.compare_digest(
            signature, expected
        ):
            raise WebhookSignatureError("Invalid webhook HMAC signature.")

        payload = _parse_json_object(raw_body)
        self._replay_cache.record_or_reject(trigger_id, delivery_id)

        delivery = VerifiedWebhookDelivery(
            trigger_id=trigger_id,
            delivery_id=delivery_id,
            timestamp=timestamp,
            payload=payload,
            raw_body_sha256=hashlib.sha256(raw_body).hexdigest(),
        )
        return trigger, delivery


def _parse_signature_headers(headers: dict[str, str]) -> tuple[int, str, str]:
    lowered = {k.lower(): v.strip() for k, v in headers.items()}
    timestamp_raw = lowered.get(WEBHOOK_TIMESTAMP_HEADER.lower(), "")
    delivery_id = lowered.get(WEBHOOK_DELIVERY_HEADER.lower(), "")
    signature = lowered.get(WEBHOOK_SIGNATURE_HEADER.lower(), "")
    if not timestamp_raw or not delivery_id or not signature:
        raise WebhookSignatureError(
            "Missing required webhook signature headers "
            f"({WEBHOOK_TIMESTAMP_HEADER}, {WEBHOOK_DELIVERY_HEADER}, {WEBHOOK_SIGNATURE_HEADER})."
        )
    if not _DELIVERY_ID_RE.match(delivery_id):
        raise WebhookSignatureError("Malformed webhook delivery identifier.")
    try:
        timestamp = int(timestamp_raw)
    except ValueError as exc:
        raise WebhookSignatureError("Webhook timestamp must be a Unix epoch integer.") from exc
    return timestamp, delivery_id, signature


def _parse_json_object(raw_body: bytes) -> dict[str, Any]:
    if not raw_body.strip():
        return {}
    try:
        decoded = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise WebhookValidationError(f"Webhook body must be valid UTF-8 JSON: {exc}") from exc
    if not isinstance(decoded, dict):
        raise WebhookValidationError("Webhook JSON body must be an object.")
    return decoded
