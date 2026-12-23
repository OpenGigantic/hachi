"""Tests for how the TUI handles a failing gateway client, trust bar, and chat stream."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from hachi.client.gaps import placeholder_trust_bar
from hachi.client.gateway import GatewayError
from hachi.client.sse import RuntimeEvent
from hachi.tui.cockpit import app as app_module
from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.composer import Composer
from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.screen import CockpitScreen
from hachi.tui.cockpit.trust_bar import TrustBar
from hachi.tui.cockpit.views.chat import ChatView


def _errors(caplog: pytest.LogCaptureFixture, logger: str) -> list[tuple[str, bool]]:
    return [
        (r.getMessage(), r.exc_info is not None)
        for r in caplog.records
        if r.name == logger and r.levelno == logging.ERROR
    ]


def test_a_client_that_cannot_be_built_leaves_the_cockpit_offline(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _broken_client(*_args: object, **_kwargs: object) -> None:
        raise ValueError("bad gateway URL")

    monkeypatch.setattr("hachi.client.gateway.GatewayClient", _broken_client)
    with caplog.at_level(logging.ERROR, logger=app_module.__name__):
        app = CockpitApp(base_url="http://gateway.test")
    assert app.cockpit_data.is_live is False
    assert _errors(caplog, app_module.__name__) == [("building the gateway client failed", True)]


def test_a_trust_bar_updated_before_it_is_mounted_keeps_the_snapshot() -> None:
    bar = TrustBar()
    snapshot = placeholder_trust_bar()
    bar.set_snapshot(snapshot, view_label="chat")
    assert bar._snapshot == snapshot


def _failing_stream(error: Exception) -> Any:
    def _stream(*_args: object, **_kwargs: object) -> Iterator[RuntimeEvent]:
        raise error
        yield  # pragma: no cover - makes this a generator

    return _stream


@pytest.mark.parametrize(
    ("error", "logged"),
    [
        (GatewayError("SSE /sessions/s1/stream → 500", 500), []),
        (
            ValueError("bad frame"),
            [("chat stream failed on an unexpected error", True)],
        ),
    ],
    ids=["gateway-error", "unexpected-error"],
)
def test_a_failed_chat_stream_ends_the_reply(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    logged: list[tuple[str, bool]],
) -> None:
    def _handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/sessions":
            return httpx.Response(200, json={"session_id": "s1"}, request=request)
        if request.method == "POST":
            return httpx.Response(200, json={}, request=request)
        return httpx.Response(404, json={"detail": "not served"}, request=request)

    real_client = httpx.Client
    transport = httpx.MockTransport(_handle)

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)
    monkeypatch.setattr(CockpitData, "stream", _failing_stream(error))
    replies: list[str] = []

    async def _body() -> None:
        async with CockpitApp(base_url="http://gateway.test").run_test(headless=True) as pilot:
            screen = pilot.app.screen
            assert isinstance(screen, CockpitScreen)
            view = screen.query_one(ChatView)
            view.query_one(Composer).value = "summarize my day"
            await pilot.press("enter")
            await pilot.app.workers.wait_for_complete()
            await pilot.pause()
            replies.extend(m.text for m in view._messages if m.speaker == "hachi")

    logger = "hachi.tui.cockpit.views.chat"
    with caplog.at_level(logging.DEBUG, logger=logger):
        asyncio.run(_body())
    assert replies[-1] == "(stream ended, no reply)"
    assert _errors(caplog, logger) == logged
