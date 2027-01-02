"""Unit tests for signed inbound webhook storage, HMAC verification, and replay protection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hachi.core.webhooks import (
    WEBHOOK_DELIVERY_HEADER,
    WEBHOOK_SIGNATURE_HEADER,
    WEBHOOK_TIMESTAMP_HEADER,
    WebhookConflictError,
    WebhookNotFoundError,
    WebhookPayloadTooLargeError,
    WebhookReplayCache,
    WebhookReplayError,
    WebhookSignatureError,
    WebhookTrigger,
    WebhookTriggerStore,
    WebhookValidationError,
    WebhookVerificationConfig,
    WebhookVerifier,
    compute_webhook_signature,
)


class _MemorySecretStore:
    """Minimal in-memory SecretStore test double."""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str, *, metadata: dict[str, Any] | None = None) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


def _signed_headers(
    secret: str, timestamp: int, delivery_id: str, raw_body: bytes
) -> dict[str, str]:
    return {
        WEBHOOK_TIMESTAMP_HEADER: str(timestamp),
        WEBHOOK_DELIVERY_HEADER: delivery_id,
        WEBHOOK_SIGNATURE_HEADER: compute_webhook_signature(
            secret, timestamp, delivery_id, raw_body
        ),
    }


def test_trigger_store_crud_and_secret_isolation(tmp_path: Path) -> None:
    secrets = _MemorySecretStore()
    storage = tmp_path / "webhook_triggers.json"
    store = WebhookTriggerStore(storage_path=storage, secret_store=secrets)  # type: ignore[arg-type]

    created, secret = store.create_trigger(
        WebhookTrigger(
            trigger_id="github-deploy",
            name="GitHub Deploy",
            action_kind="skill",
            skill_id="deploy_notifier",
        )
    )
    assert created.trigger_id == "github-deploy"
    assert len(secret) == 64
    # Secret must never be written to the metadata file on disk.
    disk_text = storage.read_text(encoding="utf-8")
    assert secret not in disk_text
    assert store.get_secret("github-deploy") == secret

    # Duplicate creation fails with 409 conflict.
    with pytest.raises(WebhookConflictError):
        store.create_trigger(created)

    # Rotation replaces the secret.
    rotated = store.rotate_secret("github-deploy")
    assert rotated != secret
    assert store.get_secret("github-deploy") == rotated

    # Deletion removes both metadata and secret.
    assert store.delete_trigger("github-deploy") is True
    assert store.get_trigger("github-deploy") is None
    assert store.get_secret("github-deploy") is None


@pytest.mark.parametrize(
    "trigger",
    [
        WebhookTrigger(trigger_id="INVALID ID", name="Bad", action_kind="skill", skill_id="s"),
        WebhookTrigger(trigger_id="no-skill", name="No Skill", action_kind="skill"),
        WebhookTrigger(trigger_id="no-event", name="No Event", action_kind="wake_event"),
    ],
)
def test_trigger_store_rejects_invalid_definitions(tmp_path: Path, trigger: WebhookTrigger) -> None:
    store = WebhookTriggerStore(
        storage_path=tmp_path / "triggers.json",
        secret_store=_MemorySecretStore(),  # type: ignore[arg-type]
    )
    with pytest.raises(WebhookValidationError):
        store.create_trigger(trigger)


def test_verifier_accepts_valid_signed_delivery_and_rejects_replays(tmp_path: Path) -> None:
    now = 1_700_000_000.0
    secrets = _MemorySecretStore()
    store = WebhookTriggerStore(
        storage_path=tmp_path / "triggers.json",
        secret_store=secrets,  # type: ignore[arg-type]
    )
    _, secret = store.create_trigger(
        WebhookTrigger(
            trigger_id="ci-alert",
            name="CI Alert",
            action_kind="wake_event",
            event_name="ci.failed",
        )
    )
    cache = WebhookReplayCache(ttl_seconds=600, clock=lambda: now)
    verifier = WebhookVerifier(
        store,
        cache,
        WebhookVerificationConfig(max_skew_seconds=300, clock=lambda: now),
    )

    body = json.dumps({"repo": "hachi", "status": "failed"}).encode("utf-8")
    headers = _signed_headers(secret, int(now), "dlv-001", body)
    trigger, delivery = verifier.verify("ci-alert", headers, body)
    assert trigger.event_name == "ci.failed"
    assert delivery.delivery_id == "dlv-001"
    assert delivery.payload == {"repo": "hachi", "status": "failed"}

    # Replaying the exact same delivery id raises WebhookReplayError.
    with pytest.raises(WebhookReplayError):
        verifier.verify("ci-alert", headers, body)


def test_verifier_rejects_tampering_skew_oversize_and_disabled(tmp_path: Path) -> None:
    now = 1_700_000_000.0
    secrets = _MemorySecretStore()
    store = WebhookTriggerStore(
        storage_path=tmp_path / "triggers.json",
        secret_store=secrets,  # type: ignore[arg-type]
    )
    _, secret = store.create_trigger(
        WebhookTrigger(
            trigger_id="alerts",
            name="Alerts",
            action_kind="skill",
            skill_id="triage",
        )
    )
    store.create_trigger(
        WebhookTrigger(
            trigger_id="paused",
            name="Paused",
            action_kind="skill",
            skill_id="triage",
            enabled=False,
        )
    )
    verifier = WebhookVerifier(
        store,
        WebhookReplayCache(clock=lambda: now),
        WebhookVerificationConfig(max_skew_seconds=60, max_body_bytes=128, clock=lambda: now),
    )
    body = b'{"severity":"high"}'
    headers = _signed_headers(secret, int(now), "dlv-1", body)

    # Tampered body fails signature check.
    with pytest.raises(WebhookSignatureError):
        verifier.verify("alerts", headers, b'{"severity":"low"}')

    # Tampered delivery id fails signature check.
    bad_id_headers = dict(headers)
    bad_id_headers[WEBHOOK_DELIVERY_HEADER] = "dlv-2"
    with pytest.raises(WebhookSignatureError):
        verifier.verify("alerts", bad_id_headers, body)

    # Stale timestamp outside skew window fails.
    stale_headers = _signed_headers(secret, int(now) - 120, "dlv-3", body)
    with pytest.raises(WebhookSignatureError):
        verifier.verify("alerts", stale_headers, body)

    # Oversized body fails with 413.
    with pytest.raises(WebhookPayloadTooLargeError):
        verifier.verify("alerts", headers, b"x" * 200)

    # Disabled or missing trigger fails with 404.
    with pytest.raises(WebhookNotFoundError):
        verifier.verify("paused", headers, body)
    with pytest.raises(WebhookNotFoundError):
        verifier.verify("unknown-trigger", headers, body)
