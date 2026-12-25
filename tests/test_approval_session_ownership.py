"""Regression tests for session-bound approval ownership (BB-345)."""

from __future__ import annotations

import hashlib
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.core.security import (
    PermissionDecision,
    PermissionRequest,
    RegistryApprover,
    get_approval_registry,
)
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

_TOKEN_A = "token-alpha-approval-test"
_HASH_A = hashlib.sha256(_TOKEN_A.encode()).hexdigest()
_HASH_B = hashlib.sha256(b"token-beta-approval-test").hexdigest()


def _new_registry() -> Any:
    return type(get_approval_registry())()


def _make_request(request_id: str, session_id: str | None = None) -> PermissionRequest:
    return PermissionRequest(
        request_id=request_id,
        operation="action",
        tool="send_email",
        target="recipient@example.com",
        reason="send status update",
        policy_summary="action:send_email",
        session_id=session_id,
    )


class TestRegistrySessionBinding:
    """RegistryApprover and PendingApprovalRegistry preserve originating session_id."""

    def test_registry_approver_binds_session_id_and_emits_it(self) -> None:
        registry = _new_registry()
        emitted: list[tuple[str, dict[str, Any]]] = []
        approver = RegistryApprover(
            registry,
            emit=lambda name, payload: emitted.append((name, payload)),
            timeout=2.0,
            session_id="sess-owner-1",
        )

        result_box: list[tuple[bool, str]] = []

        def _run() -> None:
            result_box.append(approver.require("send_email", "email Bob", "details"))

        thread = threading.Thread(target=_run)
        thread.start()

        pending: list[dict[str, Any]] = []
        for _ in range(100):
            pending = registry.list_pending()
            if pending:
                break
            threading.Event().wait(0.01)

        assert len(pending) == 1
        req_id = pending[0]["request_id"]
        assert pending[0]["session_id"] == "sess-owner-1"
        assert registry.get_session_id(req_id) == "sess-owner-1"

        requested_events = [p for name, p in emitted if name == "permission.requested"]
        assert len(requested_events) == 1
        assert requested_events[0]["session_id"] == "sess-owner-1"

        assert registry.resolve(req_id, PermissionDecision(action="approve", rationale="ok"))
        thread.join(timeout=2.0)
        assert result_box == [(True, "ok")]

    def test_unbound_request_omits_session_id_and_returns_none(self) -> None:
        registry = _new_registry()
        req = _make_request("req-unbound", session_id=None)
        registry.create(req)

        pending = registry.list_pending()
        assert len(pending) == 1
        assert "session_id" not in pending[0]
        assert registry.get_session_id("req-unbound") is None
        assert registry.get_session_id("does-not-exist") is None


class TestApprovalsOwnershipRoutes:
    """GET /approvals and POST /approvals/{id} enforce C1 session ownership."""

    def test_get_approvals_filters_out_other_callers_sessions(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cp = GatewayControlPlane()
        sess_a = cp.create_session(client_id="client-a", surface="web")["session_id"]
        sess_b = cp.create_session(client_id="client-b", surface="web")["session_id"]
        sess_legacy = cp.create_session(client_id="client-legacy", surface="web")["session_id"]
        cp.set_session_owner(sess_a, _HASH_A)
        cp.set_session_owner(sess_b, _HASH_B)

        registry = _new_registry()
        registry.create(_make_request("req-a", session_id=sess_a))
        registry.create(_make_request("req-b", session_id=sess_b))
        registry.create(_make_request("req-legacy", session_id=sess_legacy))
        registry.create(_make_request("req-unbound", session_id=None))

        monkeypatch.setattr(
            "hachi.gateway.routes.approvals.get_approval_registry", lambda: registry
        )

        app = create_gateway_app(cp, auth_token=_TOKEN_A)
        client = TestClient(app)

        resp = client.get("/approvals", headers={"Authorization": f"Bearer {_TOKEN_A}"})
        assert resp.status_code == 200
        ids = {item["request_id"] for item in resp.json()["pending"]}
        assert "req-a" in ids
        assert "req-legacy" in ids
        assert "req-unbound" in ids
        assert "req-b" not in ids

    def test_post_approval_returns_403_for_other_callers_session_and_leaves_pending(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cp = GatewayControlPlane()
        sess_b = cp.create_session(client_id="client-b", surface="web")["session_id"]
        cp.set_session_owner(sess_b, _HASH_B)

        registry = _new_registry()
        registry.create(_make_request("req-b", session_id=sess_b))

        monkeypatch.setattr(
            "hachi.gateway.routes.approvals.get_approval_registry", lambda: registry
        )

        app = create_gateway_app(cp, auth_token=_TOKEN_A)
        client = TestClient(app)

        resp = client.post(
            "/approvals/req-b",
            json={"action": "approve", "rationale": "hijack"},
            headers={"Authorization": f"Bearer {_TOKEN_A}"},
        )
        assert resp.status_code == 403
        assert [item["request_id"] for item in registry.list_pending()] == ["req-b"]

    def test_post_approval_allows_owner_and_resolves_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cp = GatewayControlPlane()
        sess_a = cp.create_session(client_id="client-a", surface="web")["session_id"]
        cp.set_session_owner(sess_a, _HASH_A)

        registry = _new_registry()
        registry.create(_make_request("req-a", session_id=sess_a))

        monkeypatch.setattr(
            "hachi.gateway.routes.approvals.get_approval_registry", lambda: registry
        )

        app = create_gateway_app(cp, auth_token=_TOKEN_A)
        client = TestClient(app)

        resp = client.post(
            "/approvals/req-a",
            json={"action": "approve", "rationale": "owner approved"},
            headers={"Authorization": f"Bearer {_TOKEN_A}"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"resolved": True}
        assert registry.list_pending() == []

    def test_no_auth_mode_exposes_and_resolves_all_approvals(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cp = GatewayControlPlane()
        sess_b = cp.create_session(client_id="client-b", surface="web")["session_id"]
        cp.set_session_owner(sess_b, _HASH_B)

        registry = _new_registry()
        registry.create(_make_request("req-b", session_id=sess_b))

        monkeypatch.setattr(
            "hachi.gateway.routes.approvals.get_approval_registry", lambda: registry
        )

        app = create_gateway_app(cp, allow_unauthenticated=True)
        client = TestClient(app)

        list_resp = client.get("/approvals")
        assert list_resp.status_code == 200
        assert [item["request_id"] for item in list_resp.json()["pending"]] == ["req-b"]

        resolve_resp = client.post("/approvals/req-b", json={"action": "deny"})
        assert resolve_resp.status_code == 200
        assert resolve_resp.json() == {"resolved": True}

    def test_approval_routes_offload_owner_lookups_and_deduplicate_per_session(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cp = GatewayControlPlane()
        sess_a = cp.create_session(client_id="client-a", surface="web")["session_id"]
        cp.set_session_owner(sess_a, _HASH_A)

        registry = _new_registry()
        registry.create(_make_request("req-a1", session_id=sess_a))
        registry.create(_make_request("req-a2", session_id=sess_a))

        monkeypatch.setattr(
            "hachi.gateway.routes.approvals.get_approval_registry", lambda: registry
        )

        orig_get_owner = cp.get_session_owner
        lookups: list[tuple[str, int]] = []

        def _spy_get_owner(sid: str) -> str | None:
            lookups.append((sid, threading.get_ident()))
            return orig_get_owner(sid)

        monkeypatch.setattr(cp, "get_session_owner", _spy_get_owner)

        app = create_gateway_app(cp, auth_token=_TOKEN_A)
        loop_threads: list[int] = []

        @app.middleware("http")
        async def _capture_loop_thread(request: Any, call_next: Any) -> Any:
            loop_threads.append(threading.get_ident())
            return await call_next(request)

        with TestClient(app) as client:
            list_resp = client.get("/approvals", headers={"Authorization": f"Bearer {_TOKEN_A}"})
            assert list_resp.status_code == 200
            assert len(list_resp.json()["pending"]) == 2
            # Two approvals in the same session trigger only one owner lookup, off the loop thread.
            assert len(lookups) == 1
            assert lookups[0][0] == sess_a
            assert lookups[0][1] != loop_threads[-1]

            resolve_resp = client.post(
                "/approvals/req-a1",
                json={"action": "approve"},
                headers={"Authorization": f"Bearer {_TOKEN_A}"},
            )
            assert resolve_resp.status_code == 200
            assert len(lookups) == 2
            assert lookups[1][1] != loop_threads[-1]


class TestRuntimeBootPassesSessionId:
    """Gateway runtime forwards session_id to boot_agent when supported."""

    def test_boot_session_agent_forwards_session_id_to_boot_agent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, Any] = {}

        def _boot_with_session(
            on_event: Any = None,
            resume_session_id: str | None = None,
            session_id: str | None = None,
        ) -> Any:
            del on_event
            captured["resume_session_id"] = resume_session_id
            captured["session_id"] = session_id
            return object()

        monkeypatch.setattr("hachi.cli.gateway_runtime._base.boot_agent", _boot_with_session)

        runtime = _InProcessGatewayRuntime()
        runtime._boot_session_agent("sess-xyz", resume_session_id="prev-1")
        assert captured == {"resume_session_id": "prev-1", "session_id": "sess-xyz"}
