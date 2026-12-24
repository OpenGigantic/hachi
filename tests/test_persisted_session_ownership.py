"""Regression tests for BB-256: persist and enforce session ownership across restarts."""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from types import SimpleNamespace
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

    def set_session_owner(self, owner_token_hash: str) -> str | None:
        self._session_store.set_session_owner(self._session_id, owner_token_hash)
        return self._session_id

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
        with patch("hachi.cli.gateway_runtime._base.get_hachi_paths", return_value=mock_paths):
            cp2 = _build_gateway_control_plane(runtime2, support2)
            assert cp2.get_session_owner(agent_sid) == _HASH_A

            app2_b = create_gateway_app(cp2, auth_token=_TOKEN_B)
            with TestClient(app2_b) as client2_b:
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
            with TestClient(app2_a) as client2_a:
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
        with patch("hachi.cli.gateway_runtime._base.get_hachi_paths", return_value=mock_paths):
            assert runtime.get_session_owner("unknown-sid") is None
            assert runtime.get_all_session_owners() == {}
            runtime.set_session_owner("unknown-sid", _HASH_A)
        assert not missing_db.exists()

    def test_live_agent_without_store_falls_back_to_durable_store(self, tmp_path: Path) -> None:
        db_path = tmp_path / "sessions.db"
        store = SessionStore(db_path=db_path)
        sid = store.start_session(model="test-model")
        store.set_session_owner(sid, _HASH_A)
        store.shutdown()

        mock_paths = MagicMock()
        mock_paths.sessions_db = db_path
        runtime = _InProcessGatewayRuntime()
        stub_no_store = SimpleNamespace(
            query_session_owner=lambda _sid: None,
            shutdown=lambda: None,
        )
        runtime._agents["stub-gateway-id"] = stub_no_store  # type: ignore[assignment]

        with patch("hachi.cli.gateway_runtime._base.get_hachi_paths", return_value=mock_paths):
            assert runtime.get_session_owner(sid) == _HASH_A
            assert runtime.get_all_session_owners() == {sid: _HASH_A}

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


class TestListEndpointsBatchHydration:
    """Verify cold lookups and list endpoints avoid per-row SQLite opens and queries."""

    def test_cold_list_endpoints_batch_load_without_per_row_store_opens(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = tmp_path / "sessions.db"
        runs_db_path = tmp_path / "runs.db"
        store = SessionStore(db_path=db_path)
        run_store = RunStateStore(db_path=runs_db_path)
        hash_b = hashlib.sha256(_TOKEN_B.encode()).hexdigest()

        owned_a_sids: list[str] = []
        owned_b_sids: list[str] = []
        for idx in range(3):
            sid_a = store.start_session(model="test-model")
            store.log_message(sid_a, role="user", content=f"a prompt {idx}")
            store.set_session_owner(sid_a, _HASH_A)
            store.log_interaction(
                session_id=sid_a,
                turn_id=f"ta-{idx}",
                user_input="q",
                agent_output="a",
            )
            owned_a_sids.append(sid_a)

            sid_b = store.start_session(model="test-model")
            store.log_message(sid_b, role="user", content=f"b prompt {idx}")
            store.set_session_owner(sid_b, hash_b)
            store.log_interaction(
                session_id=sid_b,
                turn_id=f"tb-{idx}",
                user_input="q",
                agent_output="a",
            )
            # Duplicate interaction for the same session_id to exercise deduplication.
            store.log_interaction(
                session_id=sid_b,
                turn_id=f"tb-dup-{idx}",
                user_input="q2",
                agent_output="a2",
            )
            owned_b_sids.append(sid_b)

        legacy_sid = store.start_session(model="test-model")
        store.log_message(legacy_sid, role="user", content="legacy prompt")
        store.flush_sync()
        store.shutdown()

        for idx, sid in enumerate([*owned_a_sids, *owned_b_sids, legacy_sid]):
            run_store.upsert(
                RunState(
                    run_id=f"run-{idx}",
                    session_id=sid,
                    status=RunStatus.WAITING,
                    wait=WaitCondition(kind=WaitKind.USER, key=f"k-{idx}", created_at=now_iso()),
                    resume_cursor=1,
                    payload={},
                    updated_at=now_iso(),
                )
            )
        run_store.close()

        mock_paths = MagicMock()
        mock_paths.sessions_db = db_path
        mock_paths.schedules_file = tmp_path / "schedules.json"

        store_opens = 0
        single_owner_queries = 0
        bulk_owner_queries = 0
        bulk_thread_ids: list[int] = []
        original_session_store = SessionStore

        class _CountingSessionStore(original_session_store):  # type: ignore[misc]
            def __init__(self, *args: object, **kwargs: object) -> None:
                nonlocal store_opens
                store_opens += 1
                super().__init__(*args, **kwargs)  # type: ignore[arg-type]

            def get_session_owner(self, session_id: str) -> str | None:
                nonlocal single_owner_queries
                single_owner_queries += 1
                return super().get_session_owner(session_id)

            def get_all_session_owners(self) -> dict[str, str]:
                nonlocal bulk_owner_queries
                bulk_owner_queries += 1
                bulk_thread_ids.append(threading.get_ident())
                return super().get_all_session_owners()

        runtime = _InProcessGatewayRuntime()
        support = _InProcessGatewayRuntime()
        interactions_store = original_session_store(db_path=db_path)

        monkeypatch.setattr(
            "hachi.cli.gateway_runtime._ownership.SessionStore", _CountingSessionStore
        )
        monkeypatch.setattr("hachi.cli.gateway_runtime._base.get_hachi_paths", lambda: mock_paths)
        monkeypatch.setattr(
            "hachi.core.runtime.store.RunStateStore",
            lambda: RunStateStore(db_path=runs_db_path),
        )

        try:
            cp = _build_gateway_control_plane(runtime, support)

            # 1. Seven cold sequential get_session_owner calls must open the store ONCE total.
            for sid in [*owned_a_sids, *owned_b_sids, legacy_sid]:
                cp.get_session_owner(sid)
            assert store_opens == 1
            assert bulk_owner_queries == 1
            assert single_owner_queries == 0

            app = create_gateway_app(cp, auth_token=_TOKEN_B)
            with (
                patch(
                    "hachi.gateway.routes.interactions.resolve_session_store",
                    return_value=interactions_store,
                ),
                TestClient(app) as client,
            ):
                caller_thread_id = threading.get_ident()

                # 2. GET /sessions across 7 sessions: 1 recent_sessions open + 1 bulk owner open.
                store_opens = 0
                bulk_owner_queries = 0
                bulk_thread_ids.clear()
                resp_sessions = client.get("/sessions", headers=_auth(_TOKEN_B))
                assert resp_sessions.status_code == 200
                returned_sids = {
                    s.get("id") or s.get("session_id") or "" for s in resp_sessions.json()
                }
                assert returned_sids == {*owned_b_sids, legacy_sid}
                assert store_opens <= 2
                assert bulk_owner_queries == 1
                assert single_owner_queries == 0
                assert bulk_thread_ids and all(tid != caller_thread_id for tid in bulk_thread_ids)

                # 3. GET /runs across 7 runs: 1 bulk owner query, 0 per-row queries. The gateway
                # keeps the connection that it opened before.
                store_opens = 0
                bulk_owner_queries = 0
                resp_runs = client.get("/runs", headers=_auth(_TOKEN_B))
                assert resp_runs.status_code == 200
                returned_run_sids = {r["session_id"] for r in resp_runs.json()["runs"]}
                assert returned_run_sids == {*owned_b_sids, legacy_sid}
                assert store_opens == 0
                assert bulk_owner_queries == 1
                assert single_owner_queries == 0

                # 4. GET /interactions across 9 rows: 1 bulk owner query, 0 per-row queries.
                store_opens = 0
                bulk_owner_queries = 0
                resp_interactions = client.get("/interactions", headers=_auth(_TOKEN_B))
                assert resp_interactions.status_code == 200
                returned_int_sids = {
                    item["session_id"] for item in resp_interactions.json()["interactions"]
                }
                assert returned_int_sids == set(owned_b_sids)
                assert store_opens == 0
                assert bulk_owner_queries == 1
                assert single_owner_queries == 0
        finally:
            interactions_store.shutdown()
