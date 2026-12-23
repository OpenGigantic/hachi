"""A REST tool pinned to a resolved IP still verifies TLS against the original host."""

from __future__ import annotations

import socket
from typing import TYPE_CHECKING, Any

import httpx

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.integrations.rest_adapter import UniversalRestAdapter
from hachi.og_engine.parser import OGNode

if TYPE_CHECKING:
    import pytest

_PUBLIC_IP = "93.184.216.34"


def _call_pinned_tool(monkeypatch: pytest.MonkeyPatch, endpoint: str) -> httpx.Request:
    def resolve(host: str, port: object, *args: object, **kwargs: object) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (_PUBLIC_IP, 443))]

    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.delenv("HACHI_REST_ALLOW_PRIVATE", raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr("hachi.integrations.rest_adapter.httpx.Client", client)

    registry = ToolRegistry()
    adapter = UniversalRestAdapter(registry, allowed_hosts=["api.example.com"])
    adapter.register_node_apis(
        OGNode(name="demo", role="skill", api_defs={"get_items": {"endpoint": endpoint}})
    )
    registry.execute(ToolCall(id="tc-1", name="get_items", input={}))

    [request] = sent
    return request


def test_a_pinned_https_request_names_the_host_for_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-190: TLS checked the certificate against the pinned IP, so HTTPS tools failed."""
    request = _call_pinned_tool(monkeypatch, "https://api.example.com/v1/items")

    assert request.url.host == _PUBLIC_IP
    assert request.headers["Host"] == "api.example.com"
    assert request.extensions.get("sni_hostname") == "api.example.com"


def test_a_pinned_request_keeps_the_port(monkeypatch: pytest.MonkeyPatch) -> None:
    request = _call_pinned_tool(monkeypatch, "https://api.example.com:8443/v1/items")

    assert (request.url.host, request.url.port) == (_PUBLIC_IP, 8443)
    assert request.headers["Host"] == "api.example.com:8443"
    assert request.extensions.get("sni_hostname") == "api.example.com"
