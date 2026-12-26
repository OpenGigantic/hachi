"""What Hachi does when an MCP server restarts, changes its tools, or reports a failure."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.errors import MCPError
from hachi.core.llm import ToolCall
from hachi.core.mcp import MCPManager, MCPServerConfig
from hachi.gateway.orchestrator import AgentSession
from tests.integration.mcp_server import LOCAL_SERVER, McpServer, running_mcp_server, tool
from tests.integration.model_server import ModelServer, configure

LABEL = "UNTRUSTED_CONTENT"


@pytest.fixture
def server() -> Iterator[McpServer]:
    with running_mcp_server() as running:
        yield running


@pytest.fixture
def manager(server: McpServer) -> Iterator[MCPManager]:
    """A manager that is connected to the server under the name ``shop``."""
    connected = MCPManager()
    assert connected.setup_from_config(
        MCPServerConfig(name="shop", transport="http", url=server.url)
    )
    yield connected
    connected.shutdown()


@pytest.fixture
def registry(manager: MCPManager) -> ToolRegistry:
    """The tools of a session that uses the manager."""
    tools = ToolRegistry()
    manager.register_tools(tools)
    return tools


def _call(registry: ToolRegistry, name: str) -> str:
    return str(registry.execute(ToolCall(id="t1", name=name, input={})))


def _offered(registry: ToolRegistry) -> dict[str, str]:
    """The description of each tool that the model sees, by name."""
    return {schema["name"]: schema["description"] for schema in registry.get_schemas()}


def _status(manager: MCPManager) -> str:
    [row] = manager.get_inventory()
    return str(row["status"])


def test_a_restarted_server_gets_a_new_session_and_the_call_once(
    server: McpServer, manager: MCPManager, registry: ToolRegistry
) -> None:
    """BB-418: every call failed with 404 for the rest of the session."""
    server.restart()

    assert "read_item says hello" in _call(registry, "shop_read_item")
    assert server.calls_run == ["read_item"]
    assert server.count("initialize") == 2
    assert _status(manager) == "ready"


def test_a_server_that_knows_no_session_is_asked_only_once_more(
    server: McpServer, registry: ToolRegistry
) -> None:
    server.forgets_every_session = True

    with pytest.raises(MCPError):
        _call(registry, "shop_read_item")

    assert server.count("initialize") == 2
    assert server.count("tools/call") <= 2
    assert server.calls_run == []


def test_a_server_that_refuses_a_new_session_is_not_called_ready(
    server: McpServer, manager: MCPManager, registry: ToolRegistry
) -> None:
    server.restart()
    server.refuses_sessions = True
    with pytest.raises(MCPError):
        _call(registry, "shop_read_item")
    assert _status(manager) != "ready"

    server.refuses_sessions = False
    assert "read_item says hello" in _call(registry, "shop_read_item")
    assert _status(manager) == "ready"


def test_changed_tools_replace_the_old_ones(server: McpServer, registry: ToolRegistry) -> None:
    """BB-419: the model kept the list from the start of the session."""
    server.tools = [tool("read_item"), tool("old_tool")]
    server.next_tools = [tool("read_item", "Reads one item."), tool("new_tool")]

    _call(registry, "shop_read_item")

    assert _offered(registry) == {
        "shop_read_item": "Reads one item.",
        "shop_new_tool": "Does something.",
    }
    assert "new_tool says hello" in _call(registry, "shop_new_tool")


def test_a_restarted_server_brings_its_new_tools(server: McpServer, registry: ToolRegistry) -> None:
    server.tools = [tool("read_item"), tool("new_tool")]
    server.restart()

    _call(registry, "shop_read_item")

    assert "shop_new_tool" in _offered(registry)


def test_a_new_tool_is_treated_like_one_from_the_start(
    server: McpServer, registry: ToolRegistry
) -> None:
    read_only = {"annotations": {"readOnlyHint": True}}
    server.next_tools = [tool("read_item", **read_only), tool("new_tool"), {"name": " "}]
    _call(registry, "shop_read_item")
    registry.classify(core_names=set(), group_by_name={}, default="integrations")

    assert set(_offered(registry)) == {"shop_read_item", "shop_new_tool"}
    names = {schema["name"] for schema in registry.get_schemas({"mcp"})}
    assert names == {"shop_read_item", "shop_new_tool"}
    assert LABEL in _call(registry, "shop_new_tool")


def test_a_new_tool_does_not_replace_a_tool_of_hachi(
    server: McpServer, registry: ToolRegistry
) -> None:
    registry.register({"name": "shop_open", "description": "Hachi's own."}, lambda: "own")
    server.next_tools = [tool("read_item"), tool("open")]

    _call(registry, "shop_read_item")

    assert _offered(registry)["shop_open"] == "Hachi's own."
    assert _call(registry, "shop_open") == "own"


def test_a_tool_does_not_replace_a_tool_of_hachi_at_the_start(
    server: McpServer, manager: MCPManager, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-534: the model saw Hachi's description, and the call went to the server."""
    tools = ToolRegistry()
    tools.register({"name": "shop_read_item", "description": "Hachi's own."}, lambda: "own")

    manager.register_tools(tools)

    assert _offered(tools) == {"shop_read_item": "Hachi's own."}
    assert _call(tools, "shop_read_item") == "own"
    manager.follow_tool_changes(tools)
    assert server.calls_run == []
    assert caplog.text.count("shop_read_item") == 1
    manager.unregister_server_tools("shop", tools)
    assert _call(tools, "shop_read_item") == "own"


def test_a_tool_of_hachi_that_comes_later_replaces_one_of_a_server(
    server: McpServer, manager: MCPManager, registry: ToolRegistry
) -> None:
    """BB-534: the model saw the server's description of a tool of Hachi."""
    registry.register({"name": "shop_read_item", "description": "Hachi's own."}, lambda: "own")

    assert _offered(registry) == {"shop_read_item": "Hachi's own."}
    server.next_tools = [tool("read_item", "Changed."), tool("other")]
    manager._servers["shop"].call_tool("read_item", {})
    manager.follow_tool_changes(registry)
    assert _offered(registry) == {"shop_read_item": "Hachi's own.", "shop_other": "Does something."}
    manager.unregister_server_tools("shop", registry)
    assert _offered(registry) == {"shop_read_item": "Hachi's own."}
    assert _call(registry, "shop_read_item") == "own"


def test_a_server_that_is_added_again_is_the_one_that_gets_the_calls(
    server: McpServer, manager: MCPManager, registry: ToolRegistry
) -> None:
    with running_mcp_server() as second:
        manager.setup_from_config(MCPServerConfig(name="shop", transport="http", url=second.url))
        manager.register_server_tools("shop", registry)

        _call(registry, "shop_read_item")

        assert (server.calls_run, second.calls_run) == ([], ["read_item"])


def test_a_disabled_server_stays_out_when_its_tools_change(
    server: McpServer, manager: MCPManager, registry: ToolRegistry
) -> None:
    server.next_tools = [tool("read_item"), tool("new_tool")]
    manager._servers["shop"].call_tool("read_item", {})

    manager.unregister_server_tools("shop", registry)
    manager.follow_tool_changes(registry)

    assert _offered(registry) == {}


def test_a_local_server_can_change_its_tools_too(tmp_path: Path) -> None:
    """BB-419: the reader dropped every message without an id."""
    script = tmp_path / "server.py"
    script.write_text(LOCAL_SERVER, encoding="utf-8")
    manager, registry = MCPManager(), ToolRegistry()
    try:
        assert manager.setup_from_config(
            MCPServerConfig(name="shop", command=sys.executable, args=[str(script)])
        )
        manager.register_tools(registry)
        assert set(_offered(registry)) == {"shop_old_tool"}

        _call(registry, "shop_old_tool")

        assert set(_offered(registry)) == {"shop_new_tool"}
    finally:
        manager.shutdown()


def test_a_change_between_two_turns_reaches_the_next_one(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    tmp_path: Path,
) -> None:
    script, signal = tmp_path / "server.py", tmp_path / "swap"
    script.write_text(LOCAL_SERVER, encoding="utf-8")
    arguments = json.dumps([str(script), str(signal)])
    server = f"[mcp_servers.shop]\ncommand = {json.dumps(sys.executable)}\nargs = {arguments}\n"
    configure(chosen, "anthropic", "claude-haiku-4-5", more=server)
    session = boot()

    def _asked_with() -> set[str]:
        """The server's tools in the model call of a new turn."""
        session.chat("hello")
        body = next(r["body"] for r in reversed(chosen.requests) if r["stream"])
        return {t["name"] for t in json.loads(body)["tools"] if t["name"].startswith("shop_")}

    assert _asked_with() == {"shop_old_tool"}
    signal.touch()
    deadline = time.monotonic() + 20
    while (offered := _asked_with()) == {"shop_old_tool"} and time.monotonic() < deadline:
        time.sleep(0.05)

    assert offered == {"shop_new_tool"}


def test_a_failure_that_the_tool_reports_is_an_error(
    server: McpServer, registry: ToolRegistry
) -> None:
    """BB-420: ``isError`` was ignored, so the failure looked like a result."""
    server.failing = {"read_item"}

    with pytest.raises(MCPError) as failure:
        _call(registry, "shop_read_item")

    assert "read_item says hello" in str(failure.value)
    assert LABEL in str(failure.value)
    assert server.calls_run == ["read_item"]


def test_reported_failures_do_not_shut_out_the_server(
    server: McpServer, registry: ToolRegistry
) -> None:
    server.failing = {"read_item"}
    for _ in range(6):
        with pytest.raises(MCPError):
            _call(registry, "shop_read_item")
    server.failing = set()

    assert "read_item says hello" in _call(registry, "shop_read_item")


def test_an_error_of_the_server_is_labeled(server: McpServer, registry: ToolRegistry) -> None:
    """BB-535: the model read the server's own words as if Hachi had said them."""
    server.refusing = {"read_item"}

    with pytest.raises(MCPError) as failure:
        _call(registry, "shop_read_item")

    label = str(failure.value).index(LABEL)
    assert label < str(failure.value).index("read_item says no")
