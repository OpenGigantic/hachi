"""Regression tests for Wave 2 PR 2: EventBus-driven SSE push and safe tab disconnects."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from fastapi import Request

from hachi.core.events import EventBus, RuntimeEvent, now_iso
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.openai_chat import ChatTurn, stream_chat_turn
from hachi.gateway.session_stream import StreamWindow, session_event_stream
from hachi.gateway.shared_services import ProcessSharedServices

if TYPE_CHECKING:
    import pytest


class _Request:
    def __init__(self, disconnected: bool = False) -> None:
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


def test_session_event_stream_wakes_immediately_on_eventbus_push(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a long poll_interval, publishing on EventBus wakes session_event_stream immediately."""
    bus = EventBus()
    shared = SimpleNamespace(event_bus=bus)
    monkeypatch.setattr(ProcessSharedServices, "instance", classmethod(lambda cls: shared))

    events: list[dict[str, Any]] = []
    read_count = 0

    class _PushPlane:
        def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
            nonlocal read_count
            del session_id, limit
            read_count += 1
            return {"events": [e for e in events if e["sequence"] > after]}

        def interrupt(self, session_id: str) -> dict[str, Any]:
            del session_id
            return {}

    def _publish_later() -> None:
        time.sleep(0.05)
        events.append({"sequence": 1, "event_type": "text.stream.delta", "payload": {"text": "hi"}})
        bus.publish(
            RuntimeEvent(name="text.stream.delta", payload={"text": "hi"}, timestamp=now_iso())
        )

    async def _collect_first_event() -> tuple[list[str], float]:
        window = StreamWindow(after=0, poll_interval=5.0, max_idle_cycles=2)
        stream = session_event_stream(
            cast(GatewayControlPlane, _PushPlane()),
            cast(Request, _Request(False)),
            "sess-push",
            window,
        )
        t0 = time.monotonic()
        chunks: list[str] = []
        publisher = threading.Thread(target=_publish_later, daemon=True)
        publisher.start()
        try:
            async for chunk in stream:
                chunks.append(chunk)
                if chunk.startswith("id: 1"):
                    break
        finally:
            await stream.aclose()
            publisher.join(timeout=2.0)
        return chunks, time.monotonic() - t0

    chunks, elapsed = asyncio.run(_collect_first_event())
    assert any(c.startswith("id: 1") for c in chunks)
    assert elapsed < 1.0, f"Stream waited {elapsed:.2f}s instead of waking on EventBus push"
    assert read_count <= 3


def test_passive_disconnect_window_does_not_interrupt_running_turn() -> None:
    """Passive observers (interrupt_on_disconnect=False) must not cancel active turns."""
    interrupts: list[str] = []

    class _Plane:
        def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
            del session_id, after, limit
            return {"events": []}

        def interrupt(self, session_id: str) -> dict[str, Any]:
            interrupts.append(session_id)
            return {}

    window = StreamWindow(
        after=0,
        poll_interval=0.0,
        max_idle_cycles=1,
        interrupt_on_disconnect=False,
    )

    async def _run() -> list[str]:
        stream = session_event_stream(
            cast(GatewayControlPlane, _Plane()),
            cast(Request, _Request(disconnected=True)),
            "sess-passive",
            window,
        )
        return [chunk async for chunk in stream]

    chunks = asyncio.run(_run())
    assert chunks == [": connected\n\n"]
    assert interrupts == []


def test_session_stream_interrupt_runs_off_event_loop_when_enabled() -> None:
    """When interrupt_on_disconnect=True, control_plane.interrupt must run on a worker thread."""
    interrupt_threads: list[int] = []

    class _Plane:
        def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
            del session_id, after, limit
            return {"events": []}

        def interrupt(self, session_id: str) -> dict[str, Any]:
            del session_id
            interrupt_threads.append(threading.get_ident())
            return {}

    async def _run() -> int:
        loop_tid = threading.get_ident()
        window = StreamWindow(after=0, poll_interval=0.0, max_idle_cycles=1)
        stream = session_event_stream(
            cast(GatewayControlPlane, _Plane()),
            cast(Request, _Request(disconnected=True)),
            "sess-int",
            window,
        )
        _ = [chunk async for chunk in stream]
        return loop_tid

    loop_tid = asyncio.run(_run())
    assert len(interrupt_threads) == 1
    assert interrupt_threads[0] != loop_tid


def test_openai_stream_chat_turn_wakes_on_push_without_20hz_polling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stream_chat_turn must wake from EventBus + turn_done instead of polling at 20 Hz."""
    bus = EventBus()
    shared = SimpleNamespace(event_bus=bus)
    monkeypatch.setattr(ProcessSharedServices, "instance", classmethod(lambda cls: shared))

    events: list[dict[str, Any]] = []
    read_calls = 0

    class _SlowTurnPlane:
        def get_or_create_session(self, key: str, owner_token_hash: str | None = None) -> str:
            del key, owner_token_hash
            return "sess-oai"

        def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
            nonlocal read_calls
            del session_id
            if limit != 10000:
                read_calls += 1
            return {"events": [e for e in events if e["sequence"] > after]}

        def send_message(self, session_id: str, prompt: str) -> dict[str, Any]:
            del session_id, prompt
            time.sleep(0.18)
            events.append(
                {"sequence": 1, "event_type": "text.stream.delta", "payload": {"text": "hello"}}
            )
            bus.publish(
                RuntimeEvent(
                    name="text.stream.delta", payload={"text": "hello"}, timestamp=now_iso()
                )
            )
            time.sleep(0.18)
            return {"response": "hello"}

        def interrupt(self, session_id: str) -> dict[str, Any]:
            del session_id
            return {}

        def close_session(self, session_id: str) -> dict[str, Any]:
            del session_id
            return {"closed": True}

    turn = ChatTurn(
        chat_id="chatcmpl-push",
        created=1700000000,
        model="hachi",
        prompt="hi",
        caller_hash=None,
    )

    async def _collect() -> list[str]:
        return [
            chunk
            async for chunk in stream_chat_turn(
                cast(GatewayControlPlane, _SlowTurnPlane()),
                cast(Request, _Request(False)),
                turn,
            )
        ]

    chunks = asyncio.run(_collect())
    payloads = [json.loads(c.removeprefix("data: ")) for c in chunks if c != "data: [DONE]\n\n"]
    deltas = [p["choices"][0]["delta"] for p in payloads]
    assert {"content": "hello"} in deltas
    assert chunks[-1] == "data: [DONE]\n\n"
    # Over 0.36s, a 20 Hz busy-poller executes 7+ reads; push-driven executes <= 4.
    assert read_calls <= 4, f"Expected push-driven reads <= 4, saw {read_calls}"


def test_sessions_stream_route_uses_passive_disconnect_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /sessions/{id}/stream must pass interrupt_on_disconnect=False to session_event_stream."""
    import httpx

    from hachi.gateway.fastapi_app import create_gateway_app
    from hachi.gateway.routes import sessions as sessions_route

    captured_windows: list[StreamWindow] = []

    async def _fake_stream(
        _cp: GatewayControlPlane, _req: Request, _sid: str, window: StreamWindow
    ) -> Any:
        captured_windows.append(window)
        yield ": connected\n\n"

    monkeypatch.setattr(sessions_route, "session_event_stream", _fake_stream)

    cp = GatewayControlPlane(
        read_events=lambda _sid, _after, _limit: [],
    )
    created = cp.create_session(client_id="c1", surface="web")
    sid = created["session_id"]
    app = create_gateway_app(cp, auth_token="tok")

    async def _call() -> int:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get(
                f"/sessions/{sid}/stream",
                headers={"Authorization": "Bearer tok"},
            )
            return resp.status_code

    assert asyncio.run(_call()) == 200
    assert len(captured_windows) == 1
    assert getattr(captured_windows[0], "interrupt_on_disconnect", True) is False


def test_stream_unsubscribes_from_eventbus_on_exit_and_ignores_other_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closing a stream removes its EventBus listener and sibling session events do not end idle."""
    bus = EventBus()
    shared = SimpleNamespace(event_bus=bus)
    monkeypatch.setattr(ProcessSharedServices, "instance", classmethod(lambda cls: shared))

    class _IdlePlane:
        def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
            del session_id, after, limit
            return {"events": []}

        def interrupt(self, session_id: str) -> dict[str, Any]:
            del session_id
            return {}

    async def _run() -> list[str]:
        window = StreamWindow(
            after=0,
            poll_interval=0.08,
            max_idle_cycles=2,
            interrupt_on_disconnect=False,
        )
        stream = session_event_stream(
            cast(GatewayControlPlane, _IdlePlane()),
            cast(Request, _Request(False)),
            "sess-alpha",
            window,
        )
        chunks: list[str] = []
        async for chunk in stream:
            chunks.append(chunk)
            if chunk == ": keepalive\n\n":
                # Publish events for another session; must not trigger extra keepalives.
                for _ in range(5):
                    bus.publish(
                        RuntimeEvent(
                            name="text.stream.delta",
                            payload={"session_id": "sess-beta", "text": "other"},
                            timestamp=now_iso(),
                        )
                    )
        return chunks

    chunks = asyncio.run(_run())
    assert chunks == [": connected\n\n", ": keepalive\n\n"]
    # EventBus has no leaked subscriptions after the stream exits.
    assert bus._subscriptions == []
