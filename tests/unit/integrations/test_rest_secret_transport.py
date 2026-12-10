"""A REST tool sends a vault secret only over HTTPS, or over HTTP to a loopback host."""

from __future__ import annotations

import socket
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.integrations.rest_adapter import UniversalRestAdapter
from hachi.og_engine.parser import OGNode

if TYPE_CHECKING:
    from collections.abc import Iterator

_SECRET_HEADERS = '{"Authorization": "Bearer {api_token}"}'


class _Vault:
    """Hands out one secret and records each read."""

    def __init__(self) -> None:
        self.reads: list[str] = []

    def get_token(self, key: str) -> str:
        self.reads.append(key)
        return "s3cret"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[httpx.Request]]:
    """Fake DNS and the network, and collect every request the adapter sends."""
    requests: list[httpx.Request] = []

    def resolve(host: str, port: object, *args: object, **kwargs: object) -> list[Any]:
        ip = "127.0.0.1" if host in {"localhost", "127.0.0.1"} else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 80))]

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setenv("HACHI_REST_ALLOW_PRIVATE", "true")
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr("hachi.integrations.rest_adapter.httpx.Client", client)
    yield requests


def _call(endpoint: str, headers: str, vault: _Vault) -> str:
    registry = ToolRegistry()
    adapter = UniversalRestAdapter(
        registry,
        vault=vault,  # type: ignore[arg-type]
        allowed_hosts=["api.example.com", "localhost", "127.0.0.1"],
    )
    adapter.register_node_apis(
        OGNode(
            name="demo",
            role="skill",
            api_defs={"get_items": {"endpoint": endpoint, "headers": headers}},
        )
    )
    return str(registry.execute(ToolCall(id="tc-1", name="get_items", input={})))


def test_a_secret_is_not_sent_over_plain_http(sent: list[httpx.Request]) -> None:
    """BB-194: a vault secret went to an http:// endpoint unencrypted."""
    vault = _Vault()

    result = _call("http://api.example.com/v1/items", _SECRET_HEADERS, vault)

    assert "Blocked by outbound policy" in result
    assert "https://" in result
    assert sent == []
    assert vault.reads == []


def test_a_secret_is_sent_over_https(sent: list[httpx.Request]) -> None:
    vault = _Vault()

    _call("https://api.example.com/v1/items", _SECRET_HEADERS, vault)

    [request] = sent
    assert request.headers["Authorization"] == "Bearer s3cret"
    assert vault.reads == ["api_token"]


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
def test_a_secret_may_go_over_http_to_a_loopback_host(sent: list[httpx.Request], host: str) -> None:
    vault = _Vault()

    _call(f"http://{host}:8080/v1/items", _SECRET_HEADERS, vault)

    [request] = sent
    assert request.headers["Authorization"] == "Bearer s3cret"


def test_plain_http_without_a_secret_still_works(sent: list[httpx.Request]) -> None:
    vault = _Vault()

    _call("http://api.example.com/v1/items", '{"Accept": "application/json"}', vault)

    [request] = sent
    assert "Authorization" not in request.headers
    assert vault.reads == []
