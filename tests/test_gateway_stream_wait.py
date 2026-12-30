"""Regression tests for quiet-turn waits and disconnect offload in gateway SSE streams (BB-1453)."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import TYPE_CHECKING, Any, cast

from fastapi import Request

import hachi.gateway.session_stream as session_stream_module
from hachi.gateway._running_turns import RunningTurns
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.session_stream import StreamWindow, session_event_stream

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest


class _Request:
    def __init__(self, disconnected: bool = False) -> None:
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


class _Plane:
    def __init__(self) -> None:
        self.running_turns = RunningTurns()
        self.reads = 0
        self.interrupt_threads: list[int] = []

    def read_session_events(self, session_id: str, after: int, limit: int) -> dict[str, Any]:
        del session_id, after, limit
        self.reads += 1
        return {"events": []}

    def interrupt(self, session_id: str) -> dict[str, Any]:
        del session_id
        self.interrupt_threads.append(threading.get_ident())
        return {}


async def _consume(stream: AsyncIterator[str]) -> None:
    async for _ in stream:
        pass


async def _reads_while_quiet(plane: _Plane, window: StreamWindow, duration: float) -> int:
    stream = session_event_stream(
        cast(GatewayControlPlane, plane),
        cast(Request, _Request()),
        "sess-1",
        window,
    )
    task = asyncio.create_task(_consume(stream))
    try:
        await asyncio.sleep(duration)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await stream.aclose()
    return plane.reads


def test_quiet_turn_waits_instead_of_polling_every_50ms() -> None:
    plane = _Plane()
    window = StreamWindow(after=0, poll_interval=1.0, max_idle_cycles=10)

    with plane.running_turns.answer({"sess-1"}, None):
        reads = asyncio.run(_reads_while_quiet(plane, window, duration=0.4))

    assert reads <= 2, f"A quiet turn made {reads} reads in 0.4s"


def test_quiet_turn_wakes_early_when_the_running_turns_bell_rings() -> None:
    plane = _Plane()
    window = StreamWindow(after=0, poll_interval=5.0, max_idle_cycles=10)

    async def _run() -> int:
        stream = session_event_stream(
            cast(GatewayControlPlane, plane),
            cast(Request, _Request()),
            "sess-1",
            window,
        )
        task = asyncio.create_task(_consume(stream))
        try:
            await asyncio.sleep(0.1)
            assert plane.reads == 1
            with plane.running_turns.answer({"sess-other"}, None):
                pass
            await asyncio.sleep(0.1)
            return plane.reads
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await stream.aclose()

    with plane.running_turns.answer({"sess-1"}, None):
        reads = asyncio.run(_run())

    assert reads >= 2


def test_zero_poll_interval_yields_while_a_turn_is_quiet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plane = _Plane()
    window = StreamWindow(after=0, poll_interval=0.0, max_idle_cycles=10)
    zero_sleeps = 0
    real_sleep = asyncio.sleep

    async def _count_sleep(delay: float, *args: Any, **kwargs: Any) -> Any:
        nonlocal zero_sleeps
        if delay <= 0.0:
            zero_sleeps += 1
        return await real_sleep(delay, *args, **kwargs)

    monkeypatch.setattr(session_stream_module.asyncio, "sleep", _count_sleep)
    with plane.running_turns.answer({"sess-1"}, None):
        asyncio.run(_reads_while_quiet(plane, window, duration=0.15))

    assert zero_sleeps >= 1


def test_disconnect_interrupt_runs_off_the_event_loop() -> None:
    plane = _Plane()
    window = StreamWindow(after=0, poll_interval=0.0, max_idle_cycles=1)

    async def _run() -> int:
        loop_thread = threading.get_ident()
        stream = session_event_stream(
            cast(GatewayControlPlane, plane),
            cast(Request, _Request(disconnected=True)),
            "sess-1",
            window,
        )
        chunks = [chunk async for chunk in stream]
        assert chunks == [": connected\n\n"]
        return loop_thread

    loop_thread = asyncio.run(_run())

    assert plane.reads == 0
    assert len(plane.interrupt_threads) == 1
    assert plane.interrupt_threads[0] != loop_thread
