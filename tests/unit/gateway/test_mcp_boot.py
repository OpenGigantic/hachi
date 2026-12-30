"""The MCP servers of a session start side by side (BB-421)."""

from __future__ import annotations

import threading
from typing import Any
from unittest.mock import MagicMock

from hachi.core.agent import ToolRegistry
from hachi.core.events import MCP_SERVER_FAILED, MCP_SERVER_READY, MCP_SERVER_STARTING
from hachi.core.mcp import MCPManager, MCPServerConfig
from hachi.gateway.orchestrator import _configure_mcp_servers


class _Servers(MCPManager):
    """A manager whose servers start as the test says."""

    def __init__(self, starts: dict[str, Any]) -> None:
        super().__init__()
        self._starts = starts

    def setup_from_config(self, cfg: MCPServerConfig) -> bool:
        return bool(self._starts[cfg.name]())


def _boot(manager: MCPManager, *names: str) -> list[tuple[str, str]]:
    """Start the servers from ``settings.toml``, and return the events."""
    events: list[tuple[str, str]] = []
    skills, gate = MagicMock(), MagicMock()
    skills.get_nodes_by_role.return_value = []
    gate.is_mcp_server_allowed.return_value.allowed = True
    entries = {name: {"command": "npx", "args": [name]} for name in names}
    _configure_mcp_servers(
        skills,
        manager,
        gate,
        lambda name, data: events.append((name, data["server"])),
        config={"mcp_servers": entries},
    )
    return events


def test_a_slow_server_does_not_hold_up_the_next_one() -> None:
    second_started = threading.Event()
    manager = _Servers(
        {"slow": lambda: second_started.wait(20), "quick": lambda: second_started.set() or True}
    )

    events = _boot(manager, "slow", "quick")

    assert events[:2] == [(MCP_SERVER_STARTING, "slow"), (MCP_SERVER_STARTING, "quick")]
    assert set(events[2:]) == {(MCP_SERVER_READY, "slow"), (MCP_SERVER_READY, "quick")}


def test_a_server_that_breaks_while_it_starts_does_not_stop_the_session() -> None:
    def _break() -> bool:
        raise ValueError("No closing quotation")

    events = _boot(_Servers({"broken": _break, "fine": lambda: True}), "broken", "fine")

    assert (MCP_SERVER_FAILED, "broken") in events
    assert (MCP_SERVER_READY, "fine") in events


def test_tools_have_the_same_order_whichever_server_is_first() -> None:
    """The model provider caches a request only up to its first difference."""

    def _offered(*names: str) -> list[str]:
        manager, registry = MCPManager(), ToolRegistry()
        for name in names:
            server = MagicMock(tools=[{"name": "read"}])
            manager._servers[name] = server
        manager.register_tools(registry)
        return [schema["name"] for schema in registry.get_schemas()]

    assert _offered("a", "b") == _offered("b", "a")
