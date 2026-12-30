"""What is left in the settings after a person removes a provider or the last allowed sender."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from hachi.channels.telegram_setup import load_allowlist, save_allowlist
from hachi.core.config import get_hachi_paths, load_effective_config
from hachi.core.llm import chat_model
from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.provider_admin import get_routing, list_providers, remove_provider, set_routing
from tests.integration.model_server import ModelServer, configure


def _provider(name: str, model: str, server: ModelServer) -> str:
    return (
        f'[providers.{name}]\nkind = "openai-compatible"\nmodel = "{model}"\n'
        f'base_url = "{server.url}/v1"\napi_key_env = "CHOSEN_KEY"\n'
    )


@pytest.mark.usefixtures("decoy")
def test_a_removed_provider_gets_no_more_chats(
    chosen: ModelServer, start_server: Callable[[], ModelServer], boot: Callable[[], AgentSession]
) -> None:
    """BB-575: the last one stayed in the settings, and the lists kept sending chats to it."""
    second = start_server()
    configure(chosen, "openai-compatible", "own", more=_provider("second", "big", second))
    set_routing("big", {"reasoning": ["big"], "coding": ["big", "own"]})

    remove_provider("second")
    boot().chat("Hello")

    assert [entry["name"] for entry in list_providers()["providers"]] == ["__primary__"]
    assert second.requests == []
    assert chosen.chats[0][0] == "own"


@pytest.mark.usefixtures("decoy")
def test_the_lists_keep_the_models_that_another_provider_has(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    more = "".join(_provider(name, "big", start_server()) for name in ("second", "third"))
    configure(chosen, "openai-compatible", "own", more=more)
    set_routing("own", {"reasoning": ["big", "typed-by-hand"]})

    remove_provider("second")

    [reasoning] = [e for e in get_routing()["capabilities"] if e["name"] == "reasoning"]
    assert reasoning["models"] == ["big", "typed-by-hand"]
    assert chat_model(load_effective_config()) == "big"


def test_the_last_allowed_sender_can_be_removed(isolated_hachi_home: object) -> None:
    """BB-575: the settings kept the last list that wasn't empty."""
    save_allowlist(["12345"])
    save_allowlist([])

    assert load_allowlist() == []


def test_an_empty_list_of_senders_is_not_written_to_new_settings(
    isolated_hachi_home: object,
) -> None:
    save_allowlist([])

    assert "channels" not in get_hachi_paths().global_config_toml.read_text()
