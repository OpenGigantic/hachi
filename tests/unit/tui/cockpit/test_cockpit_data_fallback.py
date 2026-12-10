"""Tests for how CockpitData falls back when a gateway call fails."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from hachi.client.gaps import placeholder_og_nodes, placeholder_skills
from hachi.client.gateway import GatewayClient
from hachi.tui.cockpit.data import CockpitData


def _live_data(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> CockpitData:
    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)
    return CockpitData(GatewayClient("http://gateway.test"))


def _records(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str, bool]]:
    return [
        (r.levelno, r.getMessage(), r.exc_info is not None)
        for r in caplog.records
        if r.name == "hachi.tui.cockpit.data"
    ]


def test_a_gateway_error_falls_back_quietly(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    data = _live_data(monkeypatch, lambda r: httpx.Response(503, json={}, request=r))
    with caplog.at_level(logging.DEBUG, logger="hachi.tui.cockpit.data"):
        assert data.skills() == placeholder_skills()
    assert _records(caplog) == [(logging.DEBUG, "skills() failed: GET /skills → 503", False)]


def test_a_body_that_is_not_json_falls_back_quietly(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    data = _live_data(monkeypatch, lambda r: httpx.Response(200, text="<html>", request=r))
    with caplog.at_level(logging.DEBUG, logger="hachi.tui.cockpit.data"):
        assert data.skills() == placeholder_skills()
    assert [level for level, _, _ in _records(caplog)] == [logging.DEBUG]


def test_a_response_the_client_cannot_adapt_is_logged_with_its_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # /og/graph should answer with an object; a list makes OgNode adaptation fail.
    data = _live_data(monkeypatch, lambda r: httpx.Response(200, json=[1, 2], request=r))
    with caplog.at_level(logging.DEBUG, logger="hachi.tui.cockpit.data"):
        assert data.og() == placeholder_og_nodes()
    assert _records(caplog) == [(logging.ERROR, "og() failed on an unexpected error", True)]


def test_a_failed_action_returns_an_empty_result(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    data = _live_data(monkeypatch, lambda r: httpx.Response(500, json={}, request=r))
    with caplog.at_level(logging.DEBUG, logger="hachi.tui.cockpit.data"):
        assert data.set_capability("gmail", enabled=True) == {}
        assert data.start_session() is None
    assert [message.split(" failed")[0] for _, message, _ in _records(caplog)] == [
        "set_capability('gmail', True)",
        "start_session()",
    ]
