"""Regression tests for gateway session lifecycle, idempotency, and async offloading (BB-364)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
from typing import Any, cast

from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane, SessionExpiredError
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.gateway.openai_chat import ChatTurn, stream_chat_turn


class _FakeRequest:
    def __init__(self, disconnected: bool = False) -> None:
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


class TestOpenAIStreamSessionCleanup:
    """stream_chat_turn must close its ephemeral session so streaming never exhausts session cap."""

    def test_consecutive_streaming_turns_do_not_exhaust_max_active_sessions(self) -> None:
        closed: list[str] = []
        cp = GatewayControlPlane(
            max_active_sessions=1,
            on_chat=lambda _sid, prompt, *, turn=None: f"echo:{prompt}",
            read_events=lambda _sid, _after, _limit: [],
            on_disconnect=lambda sid: closed.append(sid),
        )

        async def _run_one(idx: int) -> list[str]:
            turn = ChatTurn(
                chat_id=f"chatcmpl-{idx}",
                created=1700000000 + idx,
                model="hachi",
                prompt=f"hello {idx}",
                caller_hash=None,
            )
            return [
                chunk async for chunk in stream_chat_turn(cp, cast(Any, _FakeRequest(False)), turn)
            ]

        for idx in range(3):
            chunks = asyncio.run(_run_one(idx))
            assert chunks[-1] == "data: [DONE]\n\n"

        assert len(closed) == 3
        assert len(cp._connections) == 0
        assert cp._lifecycle._key_locks == {}


class TestControlPlaneSessionLifecycle:
    """Control plane must evict expired idle sessions, avoid TOCTOU duplicates, and drop lock."""

    def test_idle_ttl_evicts_expired_session_on_create(self) -> None:
        disconnected: list[str] = []
        cp = GatewayControlPlane(
            max_active_sessions=1,
            on_disconnect=lambda sid: disconnected.append(sid),
        )
        cp.set_idle_session_ttl(0.05)
        first = cp.create_session(client_id="c1", surface="web")["session_id"]
        time.sleep(0.08)

        second = cp.create_session(client_id="c2", surface="web")["session_id"]
        assert second != first
        assert disconnected == [first]
        assert first not in cp._connections
        assert second in cp._connections

    def test_get_or_create_session_is_race_free_under_concurrency(self) -> None:
        connect_calls: list[str] = []

        def _slow_connect(sid: str, _req: Any) -> None:
            time.sleep(0.05)
            connect_calls.append(sid)

        cp = GatewayControlPlane(max_active_sessions=10, on_connect=_slow_connect)
        barrier = threading.Barrier(2)

        def _worker() -> str:
            barrier.wait()
            return cp.get_or_create_session("shared-key")

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_worker)
            f2 = pool.submit(_worker)
            sid1, sid2 = f1.result(timeout=5.0), f2.result(timeout=5.0)

        assert sid1 == sid2
        assert len(connect_calls) == 1
        assert cp._lifecycle._key_locks == {}

    def test_send_message_releases_connections_lock_before_store_check(self) -> None:
        lock_was_free: list[bool] = []
        cp = GatewayControlPlane(on_chat=lambda _sid, prompt, *, turn=None: prompt)

        def _check_store(_sid: str) -> bool:
            acquired = cp._connections_lock.acquire(blocking=False)
            if acquired:
                cp._connections_lock.release()
            lock_was_free.append(acquired)
            return True

        cp._is_session_in_store = _check_store  # type: ignore[method-assign]
        try:
            cp.send_message(session_id="expired-session-1", prompt="hi")
        except SessionExpiredError:
            pass
        assert lock_was_free == [True]


class TestInFlightIdempotencyAndAsyncOffload:
    """Concurrent idempotent POSTs must coalesce and async routes must offload sync handlers."""

    def test_concurrent_idempotent_post_messages_execute_turn_once(self, monkeypatch: Any) -> None:
        chat_calls = 0
        started = threading.Event()
        release = threading.Event()

        def _slow_chat(_sid: str, prompt: str, *, turn: Any = None) -> str:
            nonlocal chat_calls
            chat_calls += 1
            started.set()
            release.wait(timeout=2.0)
            return f"reply:{prompt}"

        class _MemIdemStore:
            def __init__(self) -> None:
                self._saved: dict[tuple[str, str], dict[str, Any]] = {}

            def get_idempotent_response(self, sid: str, key: str) -> dict[str, Any] | None:
                return self._saved.get((sid, key))

            def save_idempotent_response(self, sid: str, key: str, resp: dict[str, Any]) -> None:
                self._saved[(sid, key)] = dict(resp)

        mem_store = _MemIdemStore()
        monkeypatch.setattr(
            "hachi.gateway.routes.sessions.resolve_session_store", lambda: mem_store
        )

        cp = GatewayControlPlane(on_chat=_slow_chat)
        app = create_gateway_app(control_plane=cp, auth_token="test-tok")
        headers = {"Authorization": "Bearer test-tok"}

        with TestClient(app) as client:
            sid = client.post(
                "/sessions", json={"client_id": "c", "surface": "web"}, headers=headers
            ).json()["session_id"]

            def _send() -> dict[str, Any]:
                resp = client.post(
                    f"/sessions/{sid}/messages",
                    json={"prompt": "do it once"},
                    headers={**headers, "Idempotency-Key": "idem-race-1"},
                )
                assert resp.status_code == 200
                return dict(resp.json())

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_send)
                assert started.wait(timeout=2.0)
                f2 = pool.submit(_send)
                time.sleep(0.05)
                release.set()
                r1, r2 = f1.result(timeout=5.0), f2.result(timeout=5.0)

        assert chat_calls == 1
        assert r1["response"] == "reply:do it once"
        assert r2["response"] == "reply:do it once"

    def test_async_routes_offload_control_plane_calls_off_event_loop(self) -> None:
        recorded_threads: dict[str, int] = {}

        spent_today = {
            "spent_usd": 0.0,
            "daily_cap_usd": None,
            "task_cap_usd": None,
            "date": "2026-01-01",
            "caps": {},
            "cap_variables": {},
            "caps_notice": None,
        }

        def _record(name: str, result: Any) -> Any:
            recorded_threads[name] = threading.get_ident()
            return result

        cp = GatewayControlPlane(
            get_memory=lambda: _record("memory", {"groups": {}}),
            get_memory_recall=lambda query, top_k: _record("recall", {"query": query, "hits": []}),
            get_spend=lambda session_id=None: _record("spend", {"turns": []}),
            get_spend_daily=lambda: _record("spend_daily", spent_today),
            get_capabilities=lambda: _record("capabilities", []),
            list_models=lambda: _record("models", [{"id": "claude-haiku-4-5"}]),
        )
        app = create_gateway_app(control_plane=cp, auth_token="test-tok")

        loop_thread_id: list[int] = []

        @app.get("/_loop_thread")
        async def _loop_thread() -> dict[str, int]:
            tid = threading.get_ident()
            loop_thread_id.append(tid)
            return {"tid": tid}

        headers = {"Authorization": "Bearer test-tok"}
        with TestClient(app) as client:
            assert client.get("/_loop_thread").status_code == 200
            assert client.get("/memory", headers=headers).status_code == 200
            assert client.get("/memory/recall?query=test", headers=headers).status_code == 200
            assert client.get("/spend", headers=headers).status_code == 200
            assert client.get("/spend/daily", headers=headers).status_code == 200
            assert client.get("/capabilities", headers=headers).status_code == 200
            assert client.get("/models", headers=headers).status_code == 200
            assert client.get("/v1/models", headers=headers).status_code == 200

        assert len(loop_thread_id) == 1
        event_loop_tid = loop_thread_id[0]
        for route_name in ("memory", "recall", "spend", "spend_daily", "capabilities", "models"):
            assert recorded_threads[route_name] != event_loop_tid, (
                f"Route {route_name!r} ran synchronously on the asyncio event loop thread"
            )
