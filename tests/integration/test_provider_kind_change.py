"""Another provider in the settings page doesn't inherit what belongs to the old one's server."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from hachi.core.config import get_hachi_paths, load_effective_config
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import OWN_KEY, ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")
NEW_KEY = "key-for-the-new-provider"


def _named(server: ModelServer) -> str:
    return (
        f'[providers.second]\nkind = "openai-compatible"\nmodel = "mine"\n'
        f'base_url = "{server.url}/v1"\napi_key_env = "CHOSEN_KEY"\n'
    )


@pytest.mark.parametrize("kind", ["anthropic", "openrouter", "groq", "deepseek"])
@pytest.mark.parametrize("name", ["__primary__", "second"])
def test_another_kind_does_not_take_over_the_old_address(
    chosen: ModelServer, kind: str, name: str
) -> None:
    """BB-620, BB-697: the old address was sent along, and its server got the new key."""
    configure(chosen, "openai-compatible", "mine", more=_named(chosen))
    before = get_hachi_paths().global_config_toml.read_text()
    form = {"kind": kind, "model": "new", "base_url": f"{chosen.url}/v1/", "api_key": NEW_KEY}

    with run_gateway() as gateway:
        saved = gateway.http.put(f"/config/providers/{name}", json=form)
        also = gateway.http.put("/config/provider", json={"provider": form})
        plan = {"tier": "recommended", "answers": {"provider": form}}
        setup = gateway.http.post("/setup/apply", json={"plan": plan})
        gateway.say(gateway.open_session(), "Hello")

    assert (saved.status_code, also.status_code, setup.status_code) == (400, 400, 400)
    assert "belongs to the provider you are replacing" in saved.json()["message"]
    assert get_hachi_paths().global_config_toml.read_text() == before
    assert {key for _model, key in chosen.chats} == {OWN_KEY}


def test_another_kind_without_an_address_uses_its_own_server(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "mine")

    with run_gateway() as gateway:
        shown = gateway.http.get("/config/providers").json()["providers"][0]
        form = {"kind": "groq", "headers": shown["headers"], "api_key": NEW_KEY}
        saved = gateway.http.put("/config/providers/__primary__", json=form)

    assert saved.status_code == 200, saved.text
    provider = load_effective_config().provider
    assert (provider.kind, provider.base_url, provider.headers) == ("groq", None, {})


def test_another_kind_goes_to_the_address_that_was_typed_for_it(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    configure(chosen, "openai-compatible", "mine")
    proxy = start_server()
    form = {"kind": "groq", "model": "new", "base_url": f"{proxy.url}/v1", "api_key": NEW_KEY}

    with run_gateway() as gateway:
        assert gateway.http.put("/config/providers/__primary__", json=form).status_code == 200
        gateway.say(gateway.open_session(), "Hello")

    assert ("new", NEW_KEY) in proxy.chats
    assert chosen.requests == []


@pytest.mark.parametrize(
    "kinds", [("ollama", "openai-compatible"), ("openai-compatible", "ollama")]
)
def test_one_server_can_change_the_protocol_it_speaks(
    chosen: ModelServer, kinds: tuple[str, str]
) -> None:
    """The form shows the address of these two kinds, so the person chose it."""
    configure(chosen, kinds[0], "mine")
    form = {"kind": kinds[1], "model": "new", "base_url": f"{chosen.url}/v1"}

    with run_gateway() as gateway:
        assert gateway.http.put("/config/providers/__primary__", json=form).status_code == 200

    assert load_effective_config().provider.base_url == f"{chosen.url}/v1"
