"""Every part of Hachi that calls a model does it with the user's whole provider section."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.main import app
from hachi.core.config import (
    get_hachi_paths,
    load_effective_config,
    write_global_config,
)
from hachi.core.events import SESSION_CHAT_COMPLETED
from hachi.core.llm import chat_model
from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import GatewayControlPlane, GatewayUnavailableError
from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.provider_admin import add_or_update_provider, get_routing, set_routing
from hachi.gateway.slash_commands import handle_slash_command
from tests.integration.model_server import ModelServer, configure


def _list_models() -> None:
    CliRunner().invoke(app, ["models"])


def _list_models_for_the_web() -> None:
    _InProcessGatewayRuntime().list_models()


def _write_a_title() -> None:
    store = SessionStore()
    session = store.start_session("own-model")
    store.log_message(session, "user", "When does the billing service deploy?")
    store.shutdown()
    result = CliRunner().invoke(app, ["session", "retitle", session])
    assert result.exit_code == 0, result.output


def _change_a_skill() -> None:
    skills = get_hachi_paths().skills_dir
    skills.mkdir(parents=True, exist_ok=True)
    (skills / "greeting.og").write_text("node hello\n  say: hi\n", encoding="utf-8")
    try:
        _InProcessGatewayRuntime().authoring_generate("greeting.og", "Say good morning.")
    except GatewayUnavailableError:
        pass  # What the model answers doesn't matter here.


def _saved_list(purpose: str) -> list[str]:
    routing = load_effective_config().routing
    assert routing is not None
    return routing.capabilities[purpose]


@pytest.mark.parametrize(
    "use_the_model", [_list_models, _list_models_for_the_web, _write_a_title, _change_a_skill]
)
def test_the_headers_of_the_provider_are_sent(
    decoy: ModelServer, chosen: ModelServer, use_the_model: Callable[[], None]
) -> None:
    """BB-537: a server that needs a header of its own refused these calls."""
    configure(chosen, "openai-compatible", "own-model")

    use_the_model()

    assert chosen.requests
    assert {request["tenant"] for request in chosen.requests} == {"ours"}
    assert decoy.requests == []


@pytest.mark.parametrize("routing", ["auto = true", "", 'capabilities = { coding = ["other"] }'])
def test_routing_without_a_default_uses_the_model_of_the_provider(
    decoy: ModelServer, chosen: ModelServer, boot: Callable[[], AgentSession], routing: str
) -> None:
    """BB-536: the default was a Claude model, which another provider doesn't have."""
    configure(chosen, "openai-compatible", "own-model", more=f"[routing]\n{routing}\n")

    assert boot().chat("Hello") == "Noted."

    assert get_routing()["default_model"] == "own-model"
    assert {model for model, _key in chosen.chats} == {"own-model"}


def test_routing_without_a_default_does_not_move_chats_to_another_provider(
    decoy: ModelServer,
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    boot: Callable[[], AgentSession],
) -> None:
    """BB-536: with a Claude provider set up too, every chat went to it."""
    second = start_server()
    claude = f'[providers.claude]\nkind = "anthropic"\nbase_url = "{second.url}"\n'
    claude += 'api_key_env = "CHOSEN_KEY"\n'
    configure(chosen, "openai-compatible", "own-model", more=f"[routing]\nauto = true\n{claude}")

    boot().chat("Hello")

    assert (len(chosen.chats), second.chats) == (1, [])


def test_a_save_keeps_the_default_of_routing_right(decoy: ModelServer, chosen: ModelServer) -> None:
    """BB-536: a save writes every setting, so it made the wrong default last."""
    configure(chosen, "openai-compatible", "own-model", more="[routing]\nauto = true\n")

    write_global_config(load_effective_config())

    assert get_routing()["default_model"] == "own-model"


def test_routing_that_is_saved_without_a_default_uses_the_model_of_the_provider(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    """BB-536: the web UI's form can leave the default empty."""
    configure(chosen, "openai-compatible", "own-model")

    set_routing("", {"coding": ["other"]})

    assert get_routing()["default_model"] == "own-model"


def test_a_default_that_the_user_names_stays(decoy: ModelServer, chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "own-model", more='[routing]\ndefault_model = "big"\n')

    assert get_routing()["default_model"] == "big"


@pytest.mark.parametrize("saved_before", [False, True])
def test_another_model_is_used_with_routing_too(
    decoy: ModelServer, chosen: ModelServer, boot: Callable[[], AgentSession], saved_before: bool
) -> None:
    """BB-548: the command said that it had set the model, and chats went to the old one."""
    configure(chosen, "openai-compatible", "model-a", more="[routing]\nauto = true\n")
    if saved_before:
        write_global_config(load_effective_config())

    CliRunner().invoke(app, ["config-set", "provider.model", "model-b"])
    boot().chat("Hello")

    assert [model for model, _key in chosen.chats] == ["model-b"]


def test_the_default_that_the_web_form_sends_back_follows_the_provider(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    """BB-548: the form shows the model in use, and saving it made that model the default."""
    configure(chosen, "openai-compatible", "model-a")
    set_routing("model-a", {"coding": ["other"]})

    CliRunner().invoke(app, ["config-set", "provider.model", "model-b"])

    assert get_routing()["default_model"] == "model-b"


@pytest.mark.parametrize("option", [[], ["--json"]])
@pytest.mark.parametrize(
    ("routing", "used"),
    [
        ('default_model = "big"', "big"),
        ('capabilities.reasoning = ["big"]', "big"),
        ('default_model = "big"\ncapabilities.reasoning = ["own"]', "new"),
        ('default_model = "deepseek-flash"', "new"),  # Only the model list knows its vendor.
        ('default_model = "claude-haiku-5-5"', "new"),  # Older versions saved this for everyone.
        ('capabilities.reasoning = ["claude-haiku-5-5", "big"]', "big"),
        ('default_model = "big"\ncapabilities.reasoning = ["claude-haiku-5-5"]', "big"),
    ],
)
def test_a_model_that_goes_before_the_new_one_is_pointed_out(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    routing: str,
    used: str,
    option: list[str],
) -> None:
    """BB-548: without a word, the new model wasn't used."""
    configure(chosen, "openai-compatible", "own", more=f"[routing]\n{routing}\n")

    said = CliRunner().invoke(app, ["config-set", "provider.model", "new", *option]).output

    boot().chat("Hello")
    assert [model for model, _ in chosen.chats] == [used]
    assert ("big" in said) == (used == "big")
    assert ("[routing]" in said) == (used == "big")


def _set_model_in_the_terminal(model: str, _base_url: str) -> None:
    CliRunner().invoke(app, ["config-set", "provider.model", model])


def _set_model_in_the_terminal_ui(model: str, _base_url: str) -> None:
    _InProcessGatewayRuntime().update_provider({"provider": {"model": model}})


def _set_model_in_the_web_ui(model: str, base_url: str) -> None:
    spec = {"kind": "openai-compatible", "model": model, "base_url": base_url}
    add_or_update_provider("__primary__", spec)


@pytest.mark.parametrize(
    "set_model",
    [_set_model_in_the_terminal, _set_model_in_the_terminal_ui, _set_model_in_the_web_ui],
)
def test_a_new_model_that_the_list_already_names_is_used(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    set_model: Callable[[str, str], None],
) -> None:
    """BB-558: the list then named it twice, and chats went to the model between the two."""
    listed = 'capabilities.reasoning = ["gpt-4o", "gpt-4.1", "gpt-4o-mini"]'
    configure(chosen, "openai-compatible", "gpt-4o", more=f"[routing]\n{listed}\n")

    set_model("gpt-4o-mini", f"{chosen.url}/v1")
    boot().chat("Hello")

    assert [model for model, _key in chosen.chats] == ["gpt-4o-mini"]
    assert _saved_list("reasoning") == ["gpt-4o-mini", "gpt-4.1"]


def test_the_web_settings_save_no_model_twice(decoy: ModelServer, chosen: ModelServer) -> None:
    """BB-558: the gateway saved a list as it came."""
    configure(chosen, "openai-compatible", "own")

    set_routing("own", {"reasoning": ["a", "b", " a "]})

    assert _saved_list("reasoning") == ["a", "b"]


@pytest.mark.parametrize(
    ("listed", "used"),
    [
        (["a", "b", "a"], "a"),  # BB-558: the last place of a name counted.
        (["", "b"], "b"),  # BB-559: the server was asked for a model that nobody had named.
        ([" ", ""], "own"),
    ],
)
def test_the_first_name_in_a_saved_list_is_used(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    listed: list[str],
    used: str,
) -> None:
    routing = f"[routing]\ncapabilities.reasoning = {json.dumps(listed)}\n"
    configure(chosen, "openai-compatible", "own", more=routing)

    said = chat_model(load_effective_config())
    boot().chat("Hello")

    assert (said, [model for model, _key in chosen.chats]) == (used, [used])


@pytest.mark.parametrize(
    "routing",
    [
        'default_model = "claude-haiku-5-5"',
        'capabilities.reasoning = ["claude-haiku-5-5"]',
    ],
)
def test_a_model_without_a_key_is_not_named_as_the_one_in_use(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    monkeypatch: pytest.MonkeyPatch,
    routing: str,
) -> None:
    """BB-559: the command said that this model goes before the new one, and chats used the new."""
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    claude = '[providers.claude]\nkind = "anthropic"\n'
    configure(chosen, "openai-compatible", "own", more=f"[routing]\n{routing}\n{claude}")

    said = CliRunner().invoke(app, ["config-set", "provider.model", "new"]).output
    boot().chat("Hello")

    assert [model for model, _key in chosen.chats] == ["new"]
    assert "[routing]" not in said


@pytest.mark.parametrize(
    "access", ["", 'base_url = "http://\\u0001"\napi_key_env = "CHOSEN_KEY"\n']
)
@pytest.mark.parametrize("listed", [["claude-haiku-5-5", "big"], ["big", "claude-haiku-5-5"]])
def test_a_list_works_without_the_model_that_has_no_key(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    monkeypatch: pytest.MonkeyPatch,
    listed: list[str],
    access: str,
) -> None:
    """BB-566: one model without a key or with a broken address made chats ignore the list."""
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    routing = f"[routing]\ncapabilities.reasoning = {json.dumps(listed)}\n"
    claude = f'[providers.claude]\nkind = "anthropic"\n{access}'
    configure(chosen, "openai-compatible", "own", more=routing + claude)

    said = CliRunner().invoke(app, ["config-set", "provider.model", "new"]).output
    boot().chat("Hello")

    assert [model for model, _key in chosen.chats] == ["big"]
    assert "[routing]" in said and "big" in said


def test_a_model_can_be_set_when_the_address_of_another_provider_is_broken(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    """BB-559: no client can be built for this address, and the command asks which model is used."""
    claude = '[providers.claude]\nkind = "anthropic"\napi_key_env = "CHOSEN_KEY"\n'
    claude += 'base_url = "http://\\u0001"\n'
    default = '[routing]\ndefault_model = "claude-haiku-5-5"\n'
    configure(chosen, "openai-compatible", "own", more=default + claude)

    result = CliRunner().invoke(app, ["config-set", "provider.model", "new"])

    assert (result.exit_code, load_effective_config().provider.model) == (0, "new")


@pytest.mark.parametrize(
    ("listed", "answers"), [([], "own"), (["big", "small"], "big"), (["gone", "small"], "small")]
)
def test_the_history_and_the_model_command_name_the_model_that_answers(
    chosen: ModelServer, boot: Callable[[], AgentSession], listed: list[str], answers: str
) -> None:
    """BB-568: they named the default model, also when a list or a fallback chose another."""
    lists = f"capabilities.reasoning = {json.dumps(listed)}\n" if listed else ""
    configure(chosen, "openai-compatible", "own", more=f"[routing]\n{lists}")
    chosen.missing_models = {"gone"}
    session = boot()
    events: list[dict[str, Any]] = []
    session._emit_event = lambda name, payload: events.append({"name": name, **payload})

    session.chat("Hello")

    store = SessionStore()
    [record] = store.get_interactions(session._session_id or "")
    messages = store.get_session_messages(session._session_id or "")
    store.shutdown()
    [completed] = [event for event in events if event["name"] == SESSION_CHAT_COMPLETED]
    assert record["model_used"] == answers
    assert [message["model"] for message in messages if message["role"] == "assistant"] == [answers]
    assert completed["model"] == answers
    reply = handle_slash_command(cast(GatewayControlPlane, None), "/model")
    assert reply is not None
    assert f"**{listed[0] if listed else 'own'}**" in reply["response"]
