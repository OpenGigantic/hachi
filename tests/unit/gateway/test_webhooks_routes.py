"""Gateway route tests for ``/webhooks/triggers`` and signed ``POST /webhooks/{trigger_id}``."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from hachi.core.runtime import waits
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.core.security import UNTRUSTED_MARK
from hachi.core.webhooks import (
    WEBHOOK_DELIVERY_HEADER,
    WEBHOOK_SIGNATURE_HEADER,
    WEBHOOK_TIMESTAMP_HEADER,
    WebhookReplayCache,
    WebhookTriggerStore,
    compute_webhook_signature,
)
from hachi.gateway.errors import register_local_error_handlers
from hachi.gateway.routes.webhooks import register_webhook_routes


class _MemorySecretStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str, *, metadata: dict[str, Any] | None = None) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


def _sign(secret: str, delivery_id: str, body: bytes) -> dict[str, str]:
    ts = int(time.time())
    return {
        "Content-Type": "application/json",
        WEBHOOK_TIMESTAMP_HEADER: str(ts),
        WEBHOOK_DELIVERY_HEADER: delivery_id,
        WEBHOOK_SIGNATURE_HEADER: compute_webhook_signature(secret, ts, delivery_id, body),
    }


def _make_test_app(
    tmp_path: Path,
    control_plane: MagicMock,
    *,
    token: str = "test-admin-token",
) -> FastAPI:
    app = FastAPI()
    register_local_error_handlers(app)

    def _require_auth(request: Request) -> str:
        auth = request.headers.get("authorization", "")
        if auth != f"Bearer {token}":
            raise HTTPException(status_code=401, detail="Unauthorized")
        return "owner-hash"

    store = WebhookTriggerStore(
        storage_path=tmp_path / "webhook_triggers.json",
        secret_store=_MemorySecretStore(),  # type: ignore[arg-type]
    )
    register_webhook_routes(
        app,
        control_plane,
        [Depends(_require_auth)],
        trigger_store=store,
        replay_cache=WebhookReplayCache(),
    )
    return app


def test_webhook_admin_auth_and_skill_delivery_with_untrusted_framing(tmp_path: Path) -> None:
    cp = MagicMock()
    cp.complete_chat.return_value = {"response": "Triage complete.", "session_id": "sess-wh-1"}
    app = _make_test_app(tmp_path, cp)
    client = TestClient(app)

    # Admin route rejects unauthenticated callers.
    assert client.get("/webhooks/triggers").status_code == 401

    auth_headers = {"Authorization": "Bearer test-admin-token"}
    create_resp = client.post(
        "/webhooks/triggers",
        headers=auth_headers,
        json={
            "trigger_id": "stripe-dispute",
            "name": "Stripe Dispute",
            "action_kind": "skill",
            "skill_id": "finance_agent",
            "prompt_template": "Review this dispute.",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    signing_secret = created["signing_secret"]
    assert created["trigger"]["trigger_id"] == "stripe-dispute"

    # Listing never exposes the signing secret.
    list_resp = client.get("/webhooks/triggers", headers=auth_headers)
    assert list_resp.status_code == 200
    assert signing_secret not in list_resp.text

    # Unsigned inbound delivery fails with 401 ErrorResponse.
    body = json.dumps({"dispute_id": "dp_123", "amount": 5000}).encode("utf-8")
    unsigned = client.post("/webhooks/stripe-dispute", content=body)
    assert unsigned.status_code == 401
    assert unsigned.json()["code"] == "webhook.signature_invalid"

    # Signed inbound delivery works WITHOUT bearer token and guards untrusted payload.
    signed = client.post(
        "/webhooks/stripe-dispute",
        content=body,
        headers=_sign(signing_secret, "evt-100", body),
    )
    assert signed.status_code == 200
    result = signed.json()
    assert result["status"] == "accepted"
    assert result["delivery_id"] == "evt-100"
    assert result["reply"] == "Triage complete."

    prompt_sent = cp.complete_chat.call_args.args[0]
    assert "finance_agent" in prompt_sent
    assert UNTRUSTED_MARK in prompt_sent
    assert "dp_123" in prompt_sent

    # Replaying the same delivery id returns 409 conflict.
    replay = client.post(
        "/webhooks/stripe-dispute",
        content=body,
        headers=_sign(signing_secret, "evt-100", body),
    )
    assert replay.status_code == 409
    assert replay.json()["code"] == "webhook.replay_detected"

    # Secret rotation invalidates old secret and accepts new secret.
    rot_resp = client.post("/webhooks/triggers/stripe-dispute/rotate-secret", headers=auth_headers)
    assert rot_resp.status_code == 200
    new_secret = rot_resp.json()["signing_secret"]
    assert new_secret != signing_secret

    old_sig = client.post(
        "/webhooks/stripe-dispute",
        content=body,
        headers=_sign(signing_secret, "evt-101", body),
    )
    assert old_sig.status_code == 401

    new_sig = client.post(
        "/webhooks/stripe-dispute",
        content=body,
        headers=_sign(new_secret, "evt-102", body),
    )
    assert new_sig.status_code == 200


def test_webhook_wake_event_and_wake_run_enqueue_durable_wakes(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("HACHI_DATA_DIR", str(tmp_path / "data"))
    fake_queue = MagicMock()
    cp = MagicMock()
    cp.resolve_wake_queue.return_value = fake_queue

    app = _make_test_app(tmp_path, cp)
    client = TestClient(app)
    auth_headers = {"Authorization": "Bearer test-admin-token"}

    # Prepare two waiting durable runs in SQLite RunStateStore.
    run_event = RunState(
        run_id="run-event-1",
        session_id="sess-1",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=WaitKind.EVENT, key="github.*", created_at="2026-01-01T00:00:00Z"),
        payload={"reason": "waiting for CI"},
        updated_at="2026-01-01T00:00:00Z",
    )
    run_direct = RunState(
        run_id="run-direct-1",
        session_id="sess-2",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=WaitKind.USER, key="req-1", created_at="2026-01-01T00:00:00Z"),
        payload={"reason": "waiting for external approval"},
        updated_at="2026-01-01T00:00:00Z",
    )
    store = RunStateStore()
    try:
        store.upsert(run_event)
        store.upsert(run_direct)
    finally:
        store.close()

    registry = waits.get_wait_registry()
    registry.arm(run_event.run_id, run_event.wait)  # type: ignore[arg-type]
    registry.arm(run_direct.run_id, run_direct.wait)  # type: ignore[arg-type]

    # 1. wake_event trigger
    ev_resp = client.post(
        "/webhooks/triggers",
        headers=auth_headers,
        json={
            "trigger_id": "gh-ci",
            "name": "GitHub CI",
            "action_kind": "wake_event",
            "event_name": "github.workflow_completed",
        },
    )
    assert ev_resp.status_code == 201
    ev_secret = ev_resp.json()["signing_secret"]

    ev_body = json.dumps({"conclusion": "success"}).encode("utf-8")
    ev_delivery = client.post(
        "/webhooks/gh-ci",
        content=ev_body,
        headers=_sign(ev_secret, "gh-dlv-1", ev_body),
    )
    assert ev_delivery.status_code == 200
    assert ev_delivery.json()["status"] == "woken"
    assert ev_delivery.json()["woken_run_ids"] == ["run-event-1"]
    assert fake_queue.enqueue.call_count == 1

    # 2. wake_run trigger
    wr_resp = client.post(
        "/webhooks/triggers",
        headers=auth_headers,
        json={
            "trigger_id": "resume-hook",
            "name": "Resume Run",
            "action_kind": "wake_run",
        },
    )
    assert wr_resp.status_code == 201
    wr_secret = wr_resp.json()["signing_secret"]

    wr_body = json.dumps({"run_id": "run-direct-1", "approved": True}).encode("utf-8")
    wr_delivery = client.post(
        "/webhooks/resume-hook",
        content=wr_body,
        headers=_sign(wr_secret, "wr-dlv-1", wr_body),
    )
    assert wr_delivery.status_code == 200
    assert wr_delivery.json()["status"] == "woken"
    assert wr_delivery.json()["woken_run_ids"] == ["run-direct-1"]
    assert fake_queue.enqueue.call_count == 2
