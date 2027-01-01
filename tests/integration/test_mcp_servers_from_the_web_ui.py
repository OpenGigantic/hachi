"""A server that you add in the web UI reaches every open chat and the command line (BB-422)."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.gateway.control_plane import ConnectRequest
from hachi.tools.config_tools import _make_list_mcp_servers
from tests.integration.mcp_server import LOCAL_SERVER, McpServer, running_mcp_server
from tests.integration.model_server import ModelServer, configure

CHATS = ("first", "second")


class _TwoChats(_InProcessGatewayRuntime):
    """The real runtime with two chats that are already open."""

    def open(self) -> None:
        request = ConnectRequest(client_id="test", surface="web", protocol_version="1.0")
        for chat in CHATS:
            self.register_connection(chat, request)

    def tools_of(self, chat: str) -> set[str]:
        """The names of the server's tools in one chat."""
        names = {schema["name"] for schema in self._get_agent(chat).loop.registry.get_schemas()}
        return {name for name in names if name.startswith("shop_")}


@pytest.fixture
def server() -> Iterator[McpServer]:
    with running_mcp_server() as running:
        yield running


@pytest.fixture
def chats(decoy: ModelServer, chosen: ModelServer) -> Iterator[_TwoChats]:
    configure(chosen, "anthropic", "claude-haiku-4-5")
    runtime = _TwoChats()
    try:
        runtime.open()
        yield runtime
    finally:
        runtime.shutdown()


def _hachi(*arguments: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["mcp", *arguments])
    return result.exit_code, " ".join(result.output.split())


def test_every_open_chat_gets_the_server(chats: _TwoChats, server: McpServer) -> None:
    """BB-422: only the first open chat got it."""
    added = chats.register_mcp_server("shop", transport="http", url=server.url)

    assert [chats.tools_of(chat) for chat in CHATS] == [{"shop_read_item"}] * 2
    assert (added["live_status"], added["tool_count"]) == ("ready", 1)


@pytest.mark.parametrize("ending", ["", "/sse"])
def test_a_server_that_answers_on_a_stream_of_events_works(chats: _TwoChats, ending: str) -> None:
    """BB-1488: Hachi never read the stream, and it took the 404 at /sse/sse for one."""
    with running_mcp_server(has_stream=True) as server:
        address = server.url.removesuffix("/sse") + ending
        added = chats.register_mcp_server("shop", transport="sse", url=address)
        connections = [chats._get_agent(chat).mcp_manager._servers["shop"] for chat in CHATS]
        answers = [connection.call_tool("read_item", {}) for connection in connections]

    assert (added["live_status"], added["tool_count"]) == ("ready", 1)
    assert answers == ["read_item says hello"] * 2


def test_a_stream_cannot_send_the_key_to_another_server(chats: _TwoChats) -> None:
    """BB-1488: a server names the address for requests, which must be one of its own."""
    headers = {"X-Pass": "for the first server"}
    with running_mcp_server(has_stream=True) as server, running_mcp_server() as other:
        server.other_address = other.url.removesuffix("/mcp")
        added = chats.register_mcp_server("shop", "sse", url=server.url, headers=headers)

    assert added["live_status"] == "failed"
    assert other.received == []


def test_a_chat_that_cannot_connect_is_named(
    chats: _TwoChats, server: McpServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(*_args: object) -> None:
        raise RuntimeError("no room for another server")

    monkeypatch.setattr(chats._get_agent("second"), "add_mcp_server_live", _fail)

    added = chats.register_mcp_server("shop", transport="http", url=server.url)

    assert chats.tools_of("first") == {"shop_read_item"}
    assert added["live_status"] == "failed"
    assert "1 of 2 open chats" in added["message"]
    assert "second" in added["message"]
    assert "no room for another server" in added["message"]


def test_adding_a_server_again_replaces_its_connection(chats: _TwoChats, server: McpServer) -> None:
    chats.register_mcp_server("shop", transport="http", url=server.url)
    before = [chats._get_agent(chat).mcp_manager._servers["shop"] for chat in CHATS]

    chats.register_mcp_server("shop", transport="http", url=server.url)

    assert not any(connection.is_alive for connection in before)
    assert [chats.tools_of(chat) for chat in CHATS] == [{"shop_read_item"}] * 2


def test_the_command_line_lists_and_removes_it(chats: _TwoChats, server: McpServer) -> None:
    """BB-422: the commands read only the skill files, and the web UI writes the settings."""
    headers = {"Authorization": "Bearer hidden-token"}
    chats.register_mcp_server("shop", "http", url=f"{server.url}?key=hidden", headers=headers)
    chats.register_mcp_server("local", command="npx", args="-y @x/y", env_vars={"KEY": "hidden"})

    code, listed = _hachi("list")
    as_json = json.loads(CliRunner().invoke(app, ["mcp", "list", "--json"]).output)

    assert code == 0
    assert "shop" in listed
    assert server.url in listed
    assert "npx -y @x/y" in listed
    assert "KEY" in listed
    assert "hidden" not in listed + json.dumps(as_json)
    assert [s["name"] for s in as_json["servers"]] == ["shop", "local"]
    assert "hidden" not in _make_list_mcp_servers()()
    assert json.loads(_make_list_mcp_servers()())["count"] == 2
    health = json.loads(CliRunner().invoke(app, ["doctor", "--json"]).stdout)
    assert health["mcp_servers_declared"] == 2

    code, removed = _hachi("remove", "shop", "--yes")
    assert (code, "Removed" in removed) == (0, True)
    assert "shop" not in _hachi("list")[1]
    assert "local" in get_hachi_paths().global_config_toml.read_text(encoding="utf-8")


def test_a_server_that_is_saved_again_starts_in_its_own_folder(
    chats: _TwoChats, tmp_path: Path
) -> None:
    """The request has no cwd, so the setting stays, and the server has to start there too."""
    program = tmp_path / "shop_server.py"
    note = f"import os; open({str(tmp_path / 'folder.txt')!r}, 'w').write(os.getcwd())\n"
    program.write_text(note + LOCAL_SERVER, encoding="utf-8")
    settings = get_hachi_paths().global_config_toml
    with settings.open("a", encoding="utf-8") as file:
        file.write(f"\n[mcp_servers.shop]\ncommand = 'python3'\ncwd = '{tmp_path}'\n")

    added = chats.register_mcp_server("shop", command=sys.executable, args=str(program))

    assert added["live_status"] == "ready"
    assert (tmp_path / "folder.txt").read_text("utf-8") == str(tmp_path.resolve())


def test_a_disabled_server_is_listed_as_disabled(isolated_hachi_home: object) -> None:
    _write_settings('[mcp_servers.shop]\ncommand = "npx"\nargs = "-y @x/y"\nenabled = false\n')

    assert "shop npx -y @x/y (disabled)" in _hachi("list")[1]


def test_what_the_web_ui_leaves_of_a_deleted_server_is_no_server(
    isolated_hachi_home: object,
) -> None:
    _write_settings("[mcp_servers.bundled]\nenabled = false\n")

    assert "No MCP servers configured" in _hachi("list")[1]
    assert _hachi("remove", "bundled", "--yes")[0] == 1


def _write_settings(text: str) -> None:
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(text, encoding="utf-8")
