"""The connection test of an Anthropic provider sends the saved key only where it belongs."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import patch

import httpx
import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.security import create_default_secret_store
from hachi.gateway import provider_admin

OWN = "https://claude.company.example"
SAVED_KEY = "the-key-for-the-company-server"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[httpx.Request]]:
    """Every request that leaves Hachi. The settings name the company's own server."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    create_default_secret_store().set("provider.anthropic.api_key", SAVED_KEY)
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        '[provider]\nkind = "anthropic"\nmodel = "claude-haiku-4-5"\n'
        f'base_url = "{OWN}"\napi_key_ref = "provider.anthropic.api_key"\n',
        encoding="utf-8",
    )
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": [{"id": "claude-haiku-4-5"}]})

    real_client = httpx.Client

    def client(timeout: float, follow_redirects: bool) -> httpx.Client:
        return real_client(
            timeout=timeout,
            follow_redirects=follow_redirects,
            transport=httpx.MockTransport(answer),
        )

    address = [(2, 1, 6, "", ("93.184.216.34", 443))]
    with (
        patch("hachi.gateway._net_guard.socket.getaddrinfo", return_value=address),
        patch("hachi.gateway.provider_admin.httpx.Client", client),
    ):
        yield requests


@pytest.mark.parametrize("address", ["https://other.example", "https://api.anthropic.com", ""])
def test_the_saved_key_stays_away_from_another_address(
    sent: list[httpx.Request], address: str
) -> None:
    """BB-343 for Anthropic: its address counts since BB-1434, so it has to be compared."""
    result = provider_admin.probe_provider(
        {"kind": "anthropic", "name": "__primary__", "base_url": address}
    )

    assert result["ok"] is False
    assert sent == []


@pytest.mark.parametrize("address", [OWN, OWN + "/", OWN + "/v1"])
def test_the_saved_key_is_used_at_its_own_address(sent: list[httpx.Request], address: str) -> None:
    result = provider_admin.probe_provider(
        {"kind": "anthropic", "name": "__primary__", "base_url": address}
    )

    assert result["ok"] is True
    assert [request.headers["x-api-key"] for request in sent] == [SAVED_KEY]


def test_the_request_goes_to_the_address_that_was_checked(sent: list[httpx.Request]) -> None:
    """A name that points somewhere else a moment later must not get the key."""
    provider_admin.probe_provider({"kind": "anthropic", "name": "__primary__", "base_url": OWN})
    provider_admin.test_connection("__primary__")

    assert [str(request.url) for request in sent] == ["https://93.184.216.34/v1/models"] * 2
    assert {request.headers["host"] for request in sent} == {"claude.company.example"}


@pytest.mark.parametrize("kind", ["groq", "openrouter"])
def test_a_new_key_is_not_tested_at_the_old_address(sent: list[httpx.Request], kind: str) -> None:
    """BB-620: "Test connection" sent the key of the new provider to the old one's server."""
    result = provider_admin.probe_provider(
        {"kind": kind, "name": "__primary__", "base_url": OWN, "api_key": "new-key"}
    )

    assert sent == []
    assert result["ok"] is False
    assert "belongs to the provider you are replacing" in result["detail"]
