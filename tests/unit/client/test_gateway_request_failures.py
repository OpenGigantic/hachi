"""Tests that every failed GatewayClient request raises GatewayError."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from hachi.client.gateway import GatewayClient, GatewayError
from hachi.client.sse import stream_events

_CALLS: list[tuple[str, Callable[[GatewayClient], object]]] = [
    ("GET", lambda gc: gc.list_skills()),
    ("POST", lambda gc: gc.add_memory_fact("core_memory", "x")),
    ("PUT", lambda gc: gc.set_schedule_enabled("s1", enabled=True)),
    ("DELETE", lambda gc: gc.delete_memory_fact("f1")),
    ("DELETE", lambda gc: gc.delete_schedule("s1")),
]
_CALL_IDS = ["get", "post", "put", "delete-fact", "delete-schedule"]


def _serve(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> None:
    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)


def _undecodable(request: httpx.Request) -> httpx.Response:
    raise httpx.DecodingError("Error -3 while decompressing data", request=request)


@pytest.mark.parametrize(("method", "call"), _CALLS, ids=_CALL_IDS)
def test_a_body_that_is_not_json_raises_gateway_error(
    monkeypatch: pytest.MonkeyPatch, method: str, call: Callable[[GatewayClient], object]
) -> None:
    """BB-184: a proxy page or other non-JSON body is a failed request, not a crash."""
    _serve(monkeypatch, lambda r: httpx.Response(200, text="<html>sign in</html>", request=r))
    with pytest.raises(GatewayError) as exc_info:
        call(GatewayClient("http://gateway.test"))
    assert exc_info.value.message.startswith(f"{method} /")
    assert "isn't JSON" in exc_info.value.message
    assert exc_info.value.status_code == 200


@pytest.mark.parametrize(("method", "call"), _CALLS, ids=_CALL_IDS)
def test_a_request_error_that_is_not_a_transport_error_raises_gateway_error(
    monkeypatch: pytest.MonkeyPatch, method: str, call: Callable[[GatewayClient], object]
) -> None:
    """BB-184: httpx errors outside TransportError, such as DecodingError, become GatewayError."""
    _serve(monkeypatch, _undecodable)
    with pytest.raises(GatewayError) as exc_info:
        call(GatewayClient("http://gateway.test"))
    assert exc_info.value.message.startswith(f"{method} /")
    assert "decompressing" in exc_info.value.message


def test_a_stream_request_error_raises_gateway_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-184: the event stream turns every httpx request error into GatewayError."""
    _serve(monkeypatch, _undecodable)
    with pytest.raises(GatewayError, match="decompressing"):
        list(stream_events(GatewayClient("http://gateway.test"), "sess-1"))


@pytest.mark.parametrize(("method", "call"), _CALLS, ids=_CALL_IDS)
def test_an_empty_body_reads_as_an_empty_result(
    monkeypatch: pytest.MonkeyPatch, method: str, call: Callable[[GatewayClient], object]
) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(204, request=r))
    result = call(GatewayClient("http://gateway.test"))
    assert result in ([], {})
