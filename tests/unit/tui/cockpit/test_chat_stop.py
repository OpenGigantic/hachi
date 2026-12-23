"""Escape in the TUI chat stops the turn in the gateway too (BB-375)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from textual.app import App, ComposeResult

from hachi.client.gateway import GatewayClient
from hachi.tui.cockpit.composer import Composer
from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.views.chat import ChatView

_NOTICE = "The task was stopped before it was finished."
_CANCELLED = {"session_id": "s1", "response": "[CANCELLED]", "notice": _NOTICE}


class _ChatHost(App[None]):
    """A host for the chat view."""

    def compose(self) -> ComposeResult:
        yield ChatView(id="view-chat")


class _Gateway:
    """Answers a message once the turn is interrupted, even when it refuses to do that."""

    def __init__(self, interrupt_status: int = 200) -> None:
        self.interrupts: list[str] = []
        self.asked = threading.Event()
        self.answered = threading.Event()
        self._interrupt_status = interrupt_status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/interrupt"):
            self.interrupts.append(path)
            self.answered.set()
            body = {"interrupted": True, "code": "internal", "message": "it is busy"}
            return httpx.Response(self._interrupt_status, json=body, request=request)
        if path.endswith("/messages"):
            self.asked.set()
            self.answered.wait(10)
            return httpx.Response(200, json=_CANCELLED, request=request)
        if path.endswith("/stream"):
            return httpx.Response(200, text="", request=request)
        return httpx.Response(200, json={"session_id": "s1"}, request=request)


def _transcript_after_escape(
    monkeypatch: pytest.MonkeyPatch, gateway: _Gateway, *, during_a_turn: bool = True
) -> list[str]:
    real_client = httpx.Client

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        return real_client(*args, **{**kwargs, "transport": httpx.MockTransport(gateway)})

    monkeypatch.setattr(httpx, "Client", _fake_client)

    async def _until(is_true: Callable[[], bool]) -> None:
        async with asyncio.timeout(10):
            while not is_true():
                await asyncio.sleep(0.01)

    async def _body() -> list[str]:
        async with _ChatHost().run_test(headless=True) as pilot:
            chat = pilot.app.query_one(ChatView)
            chat.populate(CockpitData(GatewayClient("http://gateway.test")))
            composer = chat.query_one(Composer)
            composer.focus()
            if during_a_turn:
                composer.value = "do it"
                await pilot.press("enter")
                await _until(gateway.asked.is_set)
            await pilot.press("escape")
            await pilot.app.workers.wait_for_complete()
            await pilot.pause()
            assert not any(m.is_streaming for m in chat._messages)
            return [m.text for m in chat._messages if m.speaker != "you"]

    return asyncio.run(_body())


def test_escape_stops_the_turn_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-375: Escape only closed the stream here, and the turn went on in the gateway."""
    gateway = _Gateway()

    transcript = _transcript_after_escape(monkeypatch, gateway)

    assert gateway.interrupts == ["/sessions/s1/interrupt"]
    assert transcript == [_NOTICE]


def test_a_stop_that_the_gateway_refuses_is_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    transcript = _transcript_after_escape(monkeypatch, _Gateway(interrupt_status=503))

    assert any("Could not stop" in line and "it is busy" in line for line in transcript)


def test_escape_without_a_turn_stops_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = _Gateway()

    assert _transcript_after_escape(monkeypatch, gateway, during_a_turn=False) == []
    assert gateway.interrupts == []
