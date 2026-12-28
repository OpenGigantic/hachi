"""An edit of a provider in the web UI leaves alone what the form doesn't show."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from hachi.core.config import get_hachi_paths, load_effective_config
from hachi.gateway.provider_admin import set_routing
from tests.integration.gateway_restarts import Gateway, run_gateway
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

PRIMARY = "__primary__"
EXTRAS = """[routing]
default_model = "mine"
model_overrides = [{ id = "mine", provider = "openai", context_window = 9999 }]
[routing.capabilities]
reasoning = ["mine"]
[routing.resilience]
max_attempts = 9
"""


def _second(server: ModelServer, more: str = "") -> str:
    return (
        '[providers.second]\nkind = "openai-compatible"\nmodel = "big"\n'
        f'base_url = "{server.url}/v1"\napi_key_env = "CHOSEN_KEY"\n{more}'
    )


def _edit(gateway: Gateway, name: str, **changes: object) -> None:
    """Send the form that the page fills in from its list of providers, with *changes*."""
    entries = gateway.http.get("/config/providers").json()["providers"]
    [entry] = [entry for entry in entries if entry["name"] == name]
    form: dict[str, Any] = {
        key: entry[key] for key in ("kind", "model", "base_url", "allowed_models", "headers")
    }
    answer = gateway.http.put(f"/config/providers/{name}", json=form | changes)
    assert answer.status_code == 200, answer.text


def test_chats_follow_a_new_model_of_another_provider(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    """BB-626: the lists kept the old model, and chats went on asking for it."""
    second = start_server()
    configure(chosen, "openai-compatible", "mine", more=_second(second))
    set_routing("mine", {"reasoning": ["big"], "coding": ["big", "typed-by-hand"]})

    with run_gateway() as gateway:
        _edit(gateway, "second", model="bigger")
        gateway.say(gateway.open_session(), "Hello")

    assert {model for model, _key in second.chats} == {"bigger"}
    routing = load_effective_config().routing
    assert routing is not None
    assert routing.capabilities["coding"] == ["bigger", "typed-by-hand"]


def _lists(gateway: Gateway) -> dict[str, list[str]]:
    rows = gateway.http.get("/config/routing").json()["capabilities"]
    return {row["name"]: row["models"] for row in rows}


def _save_routing(gateway: Gateway, **lists: list[str]) -> None:
    answer = gateway.http.put(
        "/config/routing", json={"default_model": "mine", "capabilities": lists}
    )
    assert answer.status_code == 200, answer.text


def test_chats_leave_the_server_that_the_routing_page_had_chosen(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    """BB-652: every chat went on to the old server until the gateway started again."""
    cloud, local = start_server(), start_server()
    configure(chosen, "openai-compatible", "mine", more=_second(cloud))

    with run_gateway() as gateway:
        open_chat = gateway.open_session()
        _save_routing(gateway, reasoning=["big"], coding=["big"])
        gateway.say(open_chat, "Hello")
        asked_before = len(cloud.chats)
        _edit(gateway, PRIMARY, kind="ollama", model="llama", base_url=local.url)
        assert _lists(gateway)["reasoning"] == ["llama"]
        gateway.say(open_chat, "Private")
        gateway.say(gateway.open_session(), "Private too")

    assert asked_before == 1
    assert len(cloud.chats) == asked_before
    assert [model for model, _key in local.chats] == ["llama", "llama"]


def test_a_removed_provider_is_not_asked_through_the_routing_page(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    """BB-652: the first provider was asked for the model of the removed one."""
    configure(chosen, "openai-compatible", "mine", more=_second(start_server()))

    with run_gateway() as gateway:
        gateway.open_session()
        _save_routing(gateway, reasoning=["big", "mine"])
        assert gateway.http.delete("/config/providers/second").status_code == 200
        gateway.say(gateway.open_session(), "Hello")

    assert [model for model, _key in chosen.chats] == ["mine"]


def test_routing_reaches_the_chats_from_before_a_new_memory_backend(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    """BB-652: each memory backend had its own copy of the routing."""
    second = start_server()
    configure(chosen, "openai-compatible", "mine", more=_second(second))

    with run_gateway() as gateway:
        open_chat = gateway.open_session()
        settings = get_hachi_paths().global_config_toml
        text = settings.read_text(encoding="utf-8")
        settings.write_text(text.replace("fts5_only", "in_memory"), encoding="utf-8")
        gateway.open_session()
        _save_routing(gateway, reasoning=["big"])
        gateway.say(open_chat, "Hello")

    assert [model for model, _key in second.chats] == ["big"]


def test_the_lists_forget_a_model_that_is_no_longer_allowed(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    allowed = 'allowed_models = ["big", "small"]\n'
    configure(chosen, "openai-compatible", "mine", more=_second(start_server(), allowed))
    set_routing("small", {"reasoning": ["small", "mine"]})

    with run_gateway() as gateway:
        _edit(gateway, "second", allowed_models=["big"])

    routing = load_effective_config().routing
    assert routing is not None
    assert (routing.default_model, routing.capabilities["reasoning"]) == (None, ["mine"])


def test_the_lists_keep_the_old_model_when_the_first_provider_has_it_too(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    configure(chosen, "openai-compatible", "big", more=_second(start_server()))
    set_routing("big", {"reasoning": ["big"]})

    with run_gateway() as gateway:
        _edit(gateway, "second", model="bigger")

    routing = load_effective_config().routing
    assert routing is not None
    assert routing.capabilities["reasoning"] == ["big"]


@pytest.mark.parametrize("route", [f"/config/providers/{PRIMARY}", "/config/provider"])
def test_another_kind_keeps_the_retry_settings_and_model_overrides(
    chosen: ModelServer, route: str
) -> None:
    """BB-627: the retry settings went back to their defaults with every other provider."""
    configure(chosen, "openai-compatible", "mine", more=EXTRAS)
    form = {"kind": "ollama", "model": "llama3.1:8b", "base_url": chosen.url}

    with run_gateway() as gateway:
        body = {"provider": form} if route.endswith("provider") else form
        gateway.http.put(route, json=body).raise_for_status()

    routing = load_effective_config().routing
    assert routing is not None
    assert routing.default_model == "llama3.1:8b"
    assert routing.resilience.max_attempts == 9
    assert [override["id"] for override in routing.model_overrides] == ["mine"]


@pytest.mark.parametrize("name", [PRIMARY, "second"])
def test_an_edit_keeps_that_a_server_reports_no_tokens(chosen: ModelServer, name: str) -> None:
    """BB-627: after a change of the model, the server got an option that it rejects."""
    configure(chosen, "openai-compatible", "mine", more=_second(chosen, "stream_usage = false\n"))
    settings = get_hachi_paths().global_config_toml
    text = settings.read_text(encoding="utf-8")
    settings.write_text(
        text.replace("[provider]", "[provider]\nstream_usage = false"), encoding="utf-8"
    )

    with run_gateway() as gateway:
        _edit(gateway, name, model="newer")
        config = load_effective_config()
        kept = config.provider if name == PRIMARY else config.providers["second"]
        _edit(gateway, name, base_url="https://8.8.8.8/v1")

    config = load_effective_config()
    moved = config.provider if name == PRIMARY else config.providers["second"]
    assert (kept.model, kept.stream_usage) == ("newer", False)
    assert moved.stream_usage is True


@pytest.mark.parametrize("name", ["second", PRIMARY])
def test_an_added_provider_never_replaces_one(
    chosen: ModelServer, start_server: Callable[[], ModelServer], name: str
) -> None:
    """BB-635: "Add provider" with a name that exists overwrote that provider."""
    configure(chosen, "openai-compatible", "mine", more=_second(start_server()))
    form = {"name": name, "kind": "groq", "model": "other", "api_key": "typed"}

    with run_gateway() as gateway:
        refused = gateway.http.post("/config/providers", json=form)
        added = gateway.http.post("/config/providers", json=form | {"name": "third"})

    assert (refused.status_code, refused.json()["code"]) == (409, "provider_exists")
    assert "already a provider" in refused.json()["message"]
    assert added.status_code == 200, added.text
    assert load_effective_config().providers["second"].model == "big"
    assert load_effective_config().provider.model == "mine"


def test_a_model_for_one_run_is_not_saved_with_other_changes(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-698: both forms show the model in ``HACHI_MODEL``, and sent it back to be saved."""
    configure(chosen, "openai-compatible", "mine")
    monkeypatch.setenv("HACHI_MODEL", "one-run")
    with run_gateway() as gateway:
        shown = _lists(gateway)
        _edit(gateway, PRIMARY, allowed_models=["mine", "other"])
        _save_routing(gateway, **shown | {"vision": ["eye"]})

    monkeypatch.delenv("HACHI_MODEL")
    saved = load_effective_config()
    assert shown["reasoning"] == ["one-run"]
    assert saved.provider.model == "mine"
    assert saved.provider.allowed_models == ["mine", "other"]
    assert saved.routing is not None
    assert saved.routing.capabilities["vision"] == ["eye"]
    assert saved.routing.capabilities["reasoning"] == ["mine"]
    assert "one-run" not in str(saved.routing)


def test_a_saved_model_stays_in_the_lists_when_a_run_uses_it_too(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(
        chosen, "openai-compatible", "mine", more='[routing.capabilities]\nvision = ["eye"]\n'
    )
    monkeypatch.setenv("HACHI_MODEL", "eye")

    with run_gateway() as gateway:
        _save_routing(gateway, vision=["eye"])

    routing = load_effective_config().routing
    assert routing is not None
    assert routing.capabilities["vision"] == ["eye"]


def test_a_rollback_shows_the_routing_it_restored_and_how_long_it_holds(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    """BB-699: it answered with the routing that it had just undone."""
    second = start_server()
    configure(chosen, "openai-compatible", "mine", more=_second(second))

    with run_gateway() as gateway:
        session = gateway.open_session()
        gateway.say(session, "Hello")
        _save_routing(gateway, reasoning=["big"])
        answer = gateway.http.post("/config/routing/rollback", json={}).json()
        gateway.say(session, "Hello again")

    shown = {row["name"]: row["models"] for row in answer["routing"]["capabilities"]}
    assert shown["reasoning"] == ["mine"]
    assert "until Hachi restarts" in answer["detail"]
    assert second.chats == []
