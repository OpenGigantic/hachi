"""Setup uses the address that a person names, and what belongs to a server stays there."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from typer.testing import CliRunner

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.main import app
from hachi.core.config import load_effective_config
from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.provider_admin import add_or_update_provider, list_providers
from tests.integration.model_server import OWN_KEY, ModelServer, configure

Boot = Callable[[], AgentSession]
OWN = {"X-Tenant": "ours"}


def _quickstart(*options: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["quickstart", "--yes", "--skip-verify", *options])
    return result.exit_code, " ".join(result.output.split())


@pytest.mark.parametrize("provider", ["openai-compatible", "ollama", "custom", ""])
def test_setup_uses_the_address_it_was_given(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, provider: str
) -> None:
    """BB-571: setup ignored the address without a word, and the chats went to OpenAI."""
    named = ["--provider", provider] if provider else []

    code, output = _quickstart(*named, "--base-url", f"{chosen.url}/v1", "--model", "mine")
    boot().chat("Hello")

    assert code == 0, output
    assert [model for model, _key in chosen.chats] == ["mine"]
    assert decoy.requests == []
    assert "key-of-another-provider" not in {key for _model, key in chosen.chats}


def test_setup_refuses_an_address_for_a_provider_with_its_own(decoy: ModelServer) -> None:
    """BB-571: these providers have one address."""
    code, output = _quickstart("--provider", "groq", "--base-url", "http://127.0.0.1:1/v1")

    assert code != 0
    assert "--base-url" in output
    assert "custom" in output


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("kind", ["openai-compatible", "ollama"])
def test_setup_does_not_send_the_headers_of_the_old_server_to_the_new_one(
    chosen: ModelServer, start_server: Callable[[], ModelServer], boot: Boot, kind: str
) -> None:
    """BB-572: a header can hold a password, and it was entered for another server."""
    configure(chosen, "openai-compatible", "old")
    other = start_server()

    _quickstart("--provider", kind, "--base-url", f"{other.url}/v1", "--model", "new")
    boot().chat("Hello")

    assert load_effective_config().provider.headers == {}
    assert {request["tenant"] for request in other.requests} == {None}


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("moves", [False, True])
def test_the_settings_page_keeps_headers_only_for_the_same_server(
    chosen: ModelServer, moves: bool
) -> None:
    """BB-572."""
    configure(chosen, "openai-compatible", "old")
    address = "http://127.0.0.1:1/v1" if moves else f"{chosen.url}/v1"
    runtime = _InProcessGatewayRuntime()

    runtime.update_provider({"model": "new", "base_url": address})
    runtime.shutdown()

    assert load_effective_config().provider.headers == ({} if moves else OWN)


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("moves", [False, True])
def test_config_set_keeps_the_key_and_headers_only_for_the_same_server(
    chosen: ModelServer, start_server: Callable[[], ModelServer], boot: Boot, moves: bool
) -> None:
    """BB-574: the new server got the key and the headers of the old one."""
    configure(chosen, "openai-compatible", "m")
    server = start_server() if moves else chosen

    result = CliRunner().invoke(app, ["config-set", "provider.base_url", f"{server.url}/v1/"])
    boot().chat("Hello")

    [chat] = [request for request in server.requests if request["stream"]]
    assert (chat["key"], chat["tenant"]) == (("", None) if moves else (OWN_KEY, "ours"))
    output = " ".join(result.output.split())
    assert ("belong to the old address" in output) is moves


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("moves", [False, True])
def test_the_provider_form_keeps_a_header_whose_value_it_hides(
    chosen: ModelServer, moves: bool
) -> None:
    """BB-573: the form sent the mask back, and it replaced the value."""
    configure(chosen, "openai-compatible", "old")
    [shown] = list_providers()["providers"]
    address = "http://127.0.0.1:1/v1" if moves else shown["base_url"]
    headers = {**shown["headers"], "X-New": "typed"}

    add_or_update_provider(
        "__primary__", {**shown, "model": "new", "base_url": address, "headers": headers}
    )

    kept = {} if moves else OWN
    assert load_effective_config().provider.headers == {**kept, "X-New": "typed"}
