"""A command that saves a key says when a provider uses another one."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import Gateway, run_gateway
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

PRIMARY = "provider.__primary__.api_key"
COMMANDS = (("set",), ("secrets", "--set"))


def _run(*arguments: str) -> str:
    result = CliRunner().invoke(app, list(arguments))
    assert result.exit_code == 0, result.output
    return result.output


def _type_key_on_the_page(gateway: Gateway, server: ModelServer, name: str, key: str) -> None:
    form = {"kind": "openai-compatible", "model": "mine", "base_url": f"{server.url}/v1"}
    answer = gateway.http.put(f"/config/providers/{name}", json=form | {"api_key": key})
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("command", COMMANDS)
def test_the_command_names_the_key_that_chats_use(
    chosen: ModelServer, command: tuple[str, ...]
) -> None:
    """BB-633: the command said "Saved", and chats kept the key from the web UI."""
    configure(chosen, "openai-compatible", "mine")
    with run_gateway() as gateway:
        _type_key_on_the_page(gateway, chosen, "__primary__", "typed-on-the-page")

        first = _run(*command, "OPENAI_API_KEY=typed-later")
        gateway.say(gateway.open_session(), "Hello")
        second = _run(*command, f"{PRIMARY}=typed-for-this-server")
        gateway.say(gateway.open_session(), "Hello")

    assert PRIMARY in first
    assert "main provider" in first
    assert "another key" not in second
    assert "unknown key" not in second
    keys = [key for _model, key in chosen.chats]
    assert list(dict.fromkeys(keys)) == ["typed-on-the-page", "typed-for-this-server"]


def test_the_command_names_another_provider_with_its_own_key(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "mine")
    with run_gateway() as gateway:
        _type_key_on_the_page(gateway, chosen, "second", "typed-on-the-page")

    output = _run("set", "OPENAI_API_KEY=typed-later")

    assert "provider.second.api_key" in output
    assert "main provider" not in output


def test_the_command_says_nothing_more_when_the_key_is_used(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "mine")

    assert "another key" not in _run("set", "OPENAI_API_KEY=typed-later")
    assert "another key" not in _run("set", "tavily_api_key=typed-later")


def test_a_key_is_saved_while_the_settings_file_is_broken() -> None:
    paths = get_hachi_paths()
    paths.global_config_toml.parent.mkdir(parents=True, exist_ok=True)
    paths.global_config_toml.write_text("[provider\n", encoding="utf-8")

    assert "Saved" in _run("set", "OPENAI_API_KEY=typed-later")
