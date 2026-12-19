"""Regression tests for BB-250: persist and enforce session ownership across restarts."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.gateway_server import _build_gateway_control_plane
from hachi.core.events import now_iso
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.core.sessions import SessionStore
from hachi.gateway._session_ownership import build_owner_access
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

_TOKEN_A = "owner-token-alpha"
_TOKEN_B = "caller-token-bravo"
_HASH_A = hashlib.sha256(_TOKEN_A.encode()).hexdigest()

_CONNECT_PAYLOAD = {
    "client_id": "test-client",
    "surface": "webui",
    "protocol_version": "1.0",
    "capabilities": [],
}


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class _StubAgentSession:
    """Minimal AgentSession stand-in backed by a real SessionStore for runtime bridging tests."""

    def __init__(self, store: SessionStore) -> None:
        self._session_store = store
        self._session_id = store.start_session(model="test-model")
        self._shutdown_called = False

    def set_session_owner(self, owner_token_hash: str) -> None:
        self._session_store.set_session_owner(self._session_id, owner_token_hash)

    def query_session_owner(self, session_id: str) -> str | None:
        return self._session_store.get_session_owner(session_id)

    def query_recent_sessions(self, limit: int = 10) -> tuple[dict, ...]:
        return tuple(self._session_store.get_recent_sessions(limit=limit))

    def query_session_messages(self, session_id: str, limit: int = 500) -> tuple[dict, ...]:
        return tuple(self._session_store.get_session_messages(session_id, limit=limit))

    def shutdown(self) -> None:
        self._shutdown_called = True


class TestSessionStoreControlPlaneRestart:
    """Verify GatewayControlPlane persists owner hashes to SQLite and enforces after restart."""

    def test_ownership_persisted_and_enforced_after_restart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = SessionStore(db_path=tmp_path / "sessions.db")
        run_store = RunStateStore(db_path=tmp_path / "runs.db")
        try:
            owned_sid = store.start_session(model="test-model")
            store.log_message(owned_sid, role="user", content="secret prompt")
            store.flush_sync()

            legacy_sid = store.start_session(model="test-model")
            store.log_message(legacy_sid, role="user", content="legacy prompt")
            store.flush_sync()

            owned_interaction_id = store.log_interaction(
                session_id=owned_sid,
                turn_id="t1",
                user_input="secret question",
                agent_output="secret answer",
            )
            store.log_interaction(
                session_id=legacy_sid,
                turn_id="t2",
                user_input="legacy question",
                agent_output="legacy answer",
            )

            run_store.upsert(
                RunState(
                    run_id="run-owned",
                    session_id=owned_sid,
                    status=RunStatus.WAITING,
                    wait=WaitCondition(kind=WaitKind.USER, key="k1", created_at=now_iso()),
                    resume_cursor=1,
                    payload={},
                    updated_at=now_iso(),
                )
            )
            run_store.upsert(
                RunState(
                    run_id="run-legacy",
                    session_id=legacy_sid,
                    status=RunStatus.WAITING,
                    wait=WaitCondition(kind=WaitKind.USER, key="k2", created_at=now_iso()),
                    resume_cursor=1,
                    payload={},
                    updated_at=now_iso(),
                )
            )

            # Boot instance 1 and stamp ownership on owned_sid.
            cp1 = GatewayControlPlane()
            cp1.set_owner_access(build_owner_access(None, None, store))
            cp1.set_session_owner(owned_sid, _HASH_A)
            assert store.get_session_owner(owned_sid) == _HASH_A
            assert store.get_session_owner(legacy_sid) is None

            # Simulate gateway restart: fresh control plane with empty in-memory _connections.
            cp2 = GatewayControlPlane(
                get_recent_sessions=lambda limit: list(store.get_recent_sessions(limit=limit)),
                get_session_messages=lambda sid, limit: list(
                    store.get_session_messages(sid, limit=limit)
                ),
            )
            cp2.set_owner_access(build_owner_access(None, None, store))
            assert cp2.get_session_owner(owned_sid) == _HASH_A

            monkeypatch.setattr(
                "hachi.core.runtime.store.RunStateStore",
                lambda: RunStateStore(db_path=tmp_path / "runs.db"),
            )

            # Caller B (different token) is denied access to Caller A's persisted session.
            app_b = create_gateway_app(cp2, auth_token=_TOKEN_B)
            with (
                patch(
                    "hachi.gateway.routes.interactions.resolve_session_store", return_value=store
                ),
                TestClient(app_b) as client_b,
            ):
                assert (
                    client_b.get(
                        f"/sessions/{owned_sid}/messages", headers=_auth(_TOKEN_B)
                    ).status_code
                    == 403
                )
                assert (
                    client_b.get(
                        f"/sessions/{owned_sid}/events", headers=_auth(_TOKEN_B)
                    ).status_code
                    == 403
                )
                assert (
                    client_b.delete(f"/sessions/{owned_sid}", headers=_auth(_TOKEN_B)).status_code
                    == 403
                )

                sessions_b = client_b.get("/sessions", headers=_auth(_TOKEN_B)).json()
                ids_b = {s.get("id") or s.get("session_id") or "" for s in sessions_b}
                assert owned_sid not in ids_b
                assert legacy_sid in ids_b

                runs_b = client_b.get("/runs", headers=_auth(_TOKEN_B)).json()["runs"]
                run_ids_b = {r["run_id"] for r in runs_b}
                assert "run-owned" not in run_ids_b
                assert "run-legacy" in run_ids_b
                assert client_b.get("/runs/run-owned", headers=_auth(_TOKEN_B)).status_code == 403
                assert (
                    client_b.post(
                        "/runs/run-owned/wake", json={}, headers=_auth(_TOKEN_B)
                    ).status_code
                    == 403
                )
                assert (
                    client_b.delete("/runs/run-owned", headers=_auth(_TOKEN_B)).status_code == 403
                )

                interactions_b = client_b.get("/interactions", headers=_auth(_TOKEN_B)).json()[
                    "interactions"
                ]
                interaction_sids_b = {item["session_id"] for item in interactions_b}
                assert owned_sid not in interaction_sids_b
                assert legacy_sid in interaction_sids_b
                assert (
                    client_b.get(
                        f"/interactions?session_id={owned_sid}", headers=_auth(_TOKEN_B)
                    ).status_code
                    == 403
                )
                assert (
                    client_b.put(
                        f"/interactions/{owned_interaction_id}/rating",
                        json={"rating": "down"},
                        headers=_auth(_TOKEN_B),
                    ).status_code
                    == 403
                )

            # Caller A (same token after restart) retains full access.
            app_a = create_gateway_app(cp2, auth_token=_TOKEN_A)
            with (
                patch(
                    "hachi.gateway.routes.interactions.resolve_session_store", return_value=store
                ),
                TestClient(app_a) as client_a,
            ):
                assert (
                    client_a.get(
                        f"/sessions/{owned_sid}/messages", headers=_auth(_TOKEN_A)
                    ).status_code
                    == 200
                )
                sessions_a = client_a.get("/sessions", headers=_auth(_TOKEN_A)).json()
                assert owned_sid in {s.get("id") or s.get("session_id") or "" for s in sessions_a}
                assert client_a.get("/runs/run-owned", headers=_auth(_TOKEN_A)).status_code == 200
        finally:
            run_store.close()
            store.shutdown()


class TestRuntimeOwnershipBridgingAndRestart:
    """Verify _build_gateway_control_plane + _InProcessGatewayRuntime bridge and persist IDs."""

    def test_runtime_bridges_gateway_sid_to_store_id_and_survives_restart(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "sessions.db"
        store = SessionStore(db_path=db_path)
        mock_paths = MagicMock()
        mock_paths.sessions_db = db_path
        mock_paths.schedules_file = tmp_path / "schedules.json"

        agent = _StubAgentSession(store)
        agent_sid = agent._session_id
        store.log_message(agent_sid, role="user", content="owned live message")
        store.flush_sync()

        runtime1 = _InProcessGatewayRuntime()
        support1 = _InProcessGatewayRuntime()

        with patch.object(runtime1, "_boot_session_agent", return_value=agent):
            cp1 = _build_gateway_control_plane(runtime1, support1)
            app1 = create_gateway_app(cp1, auth_token=_TOKEN_A)
            with TestClient(app1) as client1:
                resp = client1.post("/sessions", json=_CONNECT_PAYLOAD, headers=_auth(_TOKEN_A))
                assert resp.status_code == 200
                gateway_sid = resp.json()["session_id"]
                assert gateway_sid != agent_sid

        # Ownership must be persisted to the SQLite row keyed by agent_sid.
        assert store.get_session_owner(agent_sid) == _HASH_A
        # Even before restart, querying by agent_sid (as GET /sessions does) resolves HASH_A.
        assert cp1.get_session_owner(agent_sid) == _HASH_A

        # Simulate full process restart with cold runtime2 + cp2 pointing at same sessions.db.
        store.shutdown()
        runtime2 = _InProcessGatewayRuntime()
        support2 = _InProcessGatewayRuntime()
        with patch("hachi.cli.gateway_runtime._ownership.get_hachi_paths", return_value=mock_paths):
            cp2 = _build_gateway_control_plane(runtime2, support2)
            assert cp2.get_session_owner(agent_sid) == _HASH_A

            app2_b = create_gateway_app(cp2, auth_token=_TOKEN_B)
            with (
                patch("hachi.cli.gateway_runtime._base.get_hachi_paths", return_value=mock_paths),
                TestClient(app2_b) as client2_b,
            ):
                sessions_b = client2_b.get("/sessions", headers=_auth(_TOKEN_B)).json()
                assert agent_sid not in {
                    s.get("id") or s.get("session_id") or "" for s in sessions_b
                }
                assert (
                    client2_b.get(
                        f"/sessions/{agent_sid}/messages", headers=_auth(_TOKEN_B)
                    ).status_code
                    == 403
                )

            app2_a = create_gateway_app(cp2, auth_token=_TOKEN_A)
            with (
                patch("hachi.cli.gateway_runtime._base.get_hachi_paths", return_value=mock_paths),
                TestClient(app2_a) as client2_a,
            ):
                sessions_a = client2_a.get("/sessions", headers=_auth(_TOKEN_A)).json()
                assert agent_sid in {s.get("id") or s.get("session_id") or "" for s in sessions_a}
                assert (
                    client2_a.get(
                        f"/sessions/{agent_sid}/messages", headers=_auth(_TOKEN_A)
                    ).status_code
                    == 200
                )

    def test_cold_runtime_does_not_create_missing_db_on_lookup(self, tmp_path: Path) -> None:
        missing_db = tmp_path / "never_created.db"
        mock_paths = MagicMock()
        mock_paths.sessions_db = missing_db

        runtime = _InProcessGatewayRuntime()
        with patch("hachi.cli.gateway_runtime._ownership.get_hachi_paths", return_value=mock_paths):
            assert runtime.get_session_owner("unknown-sid") is None
            runtime.set_session_owner("unknown-sid", _HASH_A)
        assert not missing_db.exists()

    def test_agent_session_owner_helpers_round_trip(self, tmp_path: Path) -> None:
        from hachi.gateway.orchestrator import AgentSession

        store = SessionStore(db_path=tmp_path / "agent.db")
        try:
            loop = MagicMock()
            loop.registry = MagicMock()
            skill_engine = MagicMock()
            memory = MagicMock()
            integrations = MagicMock()
            mcp_manager = MagicMock()
            mcp_manager.get_tools.return_value = []
            permission_gate = MagicMock()

            agent = AgentSession(
                loop=loop,
                skill_engine=skill_engine,
                memory=memory,
                integrations=integrations,
                mcp_manager=mcp_manager,
                permission_gate=permission_gate,
                model_name="test-model",
            )
            assert agent.query_session_owner("missing") is None
            agent.set_session_store(store, model="test-model")
            assert agent._session_id is not None

            agent.set_session_owner(_HASH_A)
            assert agent.query_session_owner(agent._session_id) == _HASH_A
            assert store.get_session_owner(agent._session_id) == _HASH_A
        finally:
            store.shutdown()
