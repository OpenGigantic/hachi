"""Each way to set the chat model changes the model that the next chat asks.

The web UI saves the model that a person picks for every purpose in ``[routing]``, and those
lists go before the model in ``[provider]``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import ToolRegistry
from hachi.core.config import load_effective_config
from hachi.core.llm import Capability, ToolCall
from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.provider_admin import set_routing
from hachi.tools.config_tools import register_config_tools
from tests.integration.model_server import ModelServer, configure


def _run_setup(server: ModelServer, *more: str) -> str:
    result = CliRunner().invoke(
        app, ["quickstart", "--yes", "--base-url", f"{server.url}/v1", "--model", "new", *more]
    )
    assert result.exit_code == 0, result.output
    return result.output


def _set_up_the_same_provider(server: ModelServer) -> str:
    return _run_setup(server, "--provider", "openai-compatible")


def _set_up_another_provider(server: ModelServer) -> str:
    return _run_setup(server, "--provider", "ollama")


def _run_config_set(server: ModelServer) -> str:
    return CliRunner().invoke(app, ["config-set", "provider.model", "new"]).output


def _ask_the_agent(server: ModelServer) -> str:
    tools = ToolRegistry()
    register_config_tools(tools)
    change = {"key": "provider.model", "value": "new"}
    return str(tools.execute(ToolCall(id="1", name="set_agent_config", input=change)))


WAYS = [_set_up_the_same_provider, _set_up_another_provider, _run_config_set, _ask_the_agent]


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("change_the_model", WAYS)
def test_a_new_model_replaces_the_one_picked_in_the_web(
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    change_the_model: Callable[[ModelServer], str],
) -> None:
    """BB-570: setup and the agent said that they had set the model, and chats kept the old one."""
    configure(chosen, "openai-compatible", "old")
    set_routing("old", {capability.value: ["old"] for capability in Capability})

    change_the_model(chosen)
    boot().chat("Hello")

    assert load_effective_config().provider.model == "new"
    assert {model for model, _key in chosen.chats} == {"new"}


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("change_the_model", [_run_config_set, _ask_the_agent])
def test_a_change_says_when_a_list_puts_another_model_first(
    chosen: ModelServer, change_the_model: Callable[[ModelServer], str]
) -> None:
    configure(chosen, "openai-compatible", "old")
    set_routing("old", {"reasoning": ["big", "old"]})

    answer = " ".join(change_the_model(chosen).split())

    assert "[routing] section in settings.toml names big for chats" in answer
