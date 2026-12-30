"""An MCP server that is turned off, and what `hachi mcp` says and does about it."""

from __future__ import annotations

import tomllib
from typing import Any

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

# What the web UI's switch saves for a server that `hachi mcp add` made.
TURNED_OFF = "[mcp_servers.notes]\nenabled = false\n"


def _mcp(*arguments: str) -> str:
    result = CliRunner().invoke(app, ["mcp", *arguments])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def _turn_off() -> None:
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(TURNED_OFF, encoding="utf-8")


def _saved_servers() -> dict[str, Any]:
    text = get_hachi_paths().global_config_toml.read_text(encoding="utf-8")
    servers: dict[str, Any] = tomllib.loads(text).get("mcp_servers", {})
    return servers


def test_a_new_server_that_is_turned_off_is_not_called_active() -> None:
    """BB-607: the command said that a restart activates it, and it stayed off."""
    _turn_off()

    output = _mcp("add", "notes", "@example/notes")

    assert "turned off" in output
    assert "to activate" not in output
    assert _saved_servers()["notes"] == {"enabled": False}


def test_a_new_server_starts_with_the_next_start() -> None:
    assert "Restart the agent to activate" in _mcp("add", "notes", "@example/notes")


def test_a_removed_server_leaves_nothing_behind() -> None:
    """BB-607: a server added again later was off, and nothing said so."""
    _mcp("add", "notes", "@example/notes")
    _turn_off()

    _mcp("remove", "notes", "--yes")
    output = _mcp("add", "notes", "@example/notes")

    assert "notes" not in _saved_servers()
    assert "Restart the agent to activate" in output
