"""Offers the tools of MCP servers to the model, and keeps up when a server changes them."""

from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING, Any, TypeAlias
from weakref import WeakSet

from hachi.core.errors import MCPError
from hachi.core.mcp._tool_guard import build_mcp_tool_handler, sanitize_mcp_schema

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from hachi.core.agent import ToolRegistry
    from hachi.core.mcp._client import MCPServerConnection
    from hachi.core.security import ActionApprover

    # A tool as its server describes it, by the name that the model sees.
    Definitions: TypeAlias = dict[str, dict[str, Any]]
    FindServer: TypeAlias = Callable[[str], MCPServerConnection | None]

logger = logging.getLogger(__name__)

_TOOLS_CHANGED = "notifications/tools/list_changed"


def note_tool_change(message: object, changed: threading.Event) -> None:
    """Set *changed* if *message* says that the server's tools changed."""
    if isinstance(message, dict) and message.get("method") == _TOOLS_CHANGED:
        changed.set()


def note_tool_change_in(body: str, changed: threading.Event) -> None:
    """Set *changed* if a message in the body of an HTTP answer says that the tools changed."""
    if _TOOLS_CHANGED not in body:
        return
    for line in body.splitlines():
        try:
            note_tool_change(json.loads(line.removeprefix("data:")), changed)
        except json.JSONDecodeError:
            continue


class OfferedTools:
    """The tools that one registry, so one chat, holds from each MCP server.

    Attributes:
        approver: Is asked before a destructive tool runs, when none is named for its server.
        by_server: The tools of each server, by the names that the model sees.
    """

    def __init__(self, find_server: FindServer, registry: ToolRegistry) -> None:
        """Offer nothing yet.

        Args:
            find_server: Returns the connection that a server's name stands for now, if any.
            registry: Gets the tools.
        """
        self.approver: ActionApprover | None = None
        self.by_server: dict[str, Definitions] = {}
        self._find_server = find_server
        self._registry = registry
        # What was registered under each name. Hachi can register a tool of its own after it.
        self._schemas: dict[str, dict[str, Any]] = {}
        self._approvers: dict[str, ActionApprover | None] = {}
        self._lock = threading.Lock()

    def offer(
        self,
        server_name: str,
        server: MCPServerConnection,
        approver: ActionApprover | None = None,
    ) -> None:
        """Register the tools of *server* as ``{server_name}_{tool}``.

        A tool with the name of one that is there already is left out (BB-534). A tool that
        is destructive asks *approver* before each call, also one that the server adds later.
        """
        with self._lock:
            self._approvers[server_name] = approver or self.approver
            self._registry.unregister(self._registered(server_name))
            listed = _definitions(server_name, server)
            tools = _without_taken(listed, self._registry)
            self.by_server[server_name] = tools
            _note_left_out(server_name, listed, tools)
            for name, tool in tools.items():
                self._register(server_name, name, tool)

    def withdraw(self, server_name: str) -> int:
        """Remove the server's tools from the registry, and return how many there were."""
        with self._lock:
            tools = self._registered(server_name)
            self.by_server.pop(server_name, None)
            return self._registry.unregister(tools)

    def follow(self) -> None:
        """Bring the registry up to date with the servers whose tools changed.

        A server whose tools were withdrawn stays out.
        """
        for server_name in list(self.by_server):
            server = self._find_server(server_name)
            if server is None or getattr(server, "_loading", False) is True:
                continue
            try:
                server.reload_tools()
            except MCPError as exc:
                logger.warning("[mcp] %s: can't list its changed tools: %s", server_name, exc)
            with self._lock:
                if server_name in self.by_server:
                    self._replace(server_name, server)

    def _registered(self, server_name: str) -> Definitions:
        """Return the server's tools that are still in the registry."""
        schemas = {schema["name"]: schema for schema in self._registry.get_schemas()}
        return {
            name: tool
            for name, tool in self.by_server.get(server_name, {}).items()
            if name in schemas and schemas[name] is self._schemas.get(name)
        }

    def _replace(self, server_name: str, server: MCPServerConnection) -> None:
        """Register what is new or different, and remove what is gone or different."""
        before = self._registered(server_name)
        listed = _definitions(server_name, server)
        now = _without_taken(listed, self._registry, own=before)
        if now == before:
            return
        self._registry.unregister([name for name in before if now.get(name) != before[name]])
        for name, tool in now.items():
            if before.get(name) != tool:
                self._register(server_name, name, tool, group="mcp")
        self.by_server[server_name] = now
        logger.info("[mcp] %s: now offers %d tools", server_name, len(now))
        _note_left_out(server_name, listed, now)

    def _register(
        self, server_name: str, name: str, tool: dict[str, Any], group: str = "core"
    ) -> None:
        schema = sanitize_mcp_schema(server_name, tool, name)
        hints = tool.get("annotations")
        reads_only = isinstance(hints, dict) and hints.get("readOnlyHint") is True
        run_tool = self._handler(server_name, name, tool)
        self._registry.access.declare(
            run_tool, reads_only=False, sends=lambda _input: not reads_only
        )
        self._registry.register(schema, run_tool, group, is_replaceable=True)
        self._schemas[name] = schema

    def _handler(self, server_name: str, name: str, tool: dict[str, Any]) -> Callable[..., str]:
        """Return the function that runs one tool, and then keeps up with the server."""
        access, approver = self._registry.access, self._approvers[server_name]

        def run_tool(**arguments: Any) -> str:
            try:
                # The server may have a new connection, because the chats share it.
                server = self._find_server(server_name)
                if server is None or tool not in server.tools:
                    raise MCPError(
                        f"MCP server '{server_name}' changed or removed '{tool['name']}'. "
                        "Look at your tools again before you repeat the call."
                    )
                # ``ToolAccess`` has already asked, if one of its switches covers the call.
                has_asked = access.asks_before(name, run_tool, arguments)
                call = build_mcp_tool_handler(
                    server, tool, approver=None if has_asked else approver
                )
                return call(**arguments)
            finally:
                self.follow()

        return run_tool


class ToolOffers:
    """What every chat of a process holds from the MCP servers that the chats share (BB-363).

    Each chat has a registry and an approver of its own.
    """

    def __init__(self, find_server: FindServer) -> None:
        """Offer nothing yet.

        Args:
            find_server: Returns the connection that a server's name stands for now, if any.
        """
        self._find_server = find_server
        self._registries: WeakSet[ToolRegistry] = WeakSet()
        self._lock = threading.Lock()

    def in_registry(self, registry: ToolRegistry) -> OfferedTools:
        """Return what *registry* holds. The registry keeps it, so both end together."""
        with self._lock:
            offered = registry.server_tools
            if registry not in self._registries or not isinstance(offered, OfferedTools):
                offered = registry.server_tools = OfferedTools(self._find_server, registry)
                self._registries.add(registry)
            return offered

    def withdraw(self, server_name: str) -> None:
        """Remove the server's tools from every chat."""
        for offered in self._all():
            offered.withdraw(server_name)

    def names(self) -> dict[str, list[str]]:
        """Return the names of each server's tools, in any chat."""
        found: dict[str, dict[str, None]] = {}
        for offered in self._all():
            for server_name, tools in list(offered.by_server.items()):
                found.setdefault(server_name, {}).update(dict.fromkeys(tools))
        return {server_name: list(tools) for server_name, tools in found.items()}

    def _all(self) -> list[OfferedTools]:
        with self._lock:
            held = [registry.server_tools for registry in self._registries]
        return [offered for offered in held if isinstance(offered, OfferedTools)]


def _definitions(server_name: str, server: MCPServerConnection) -> Definitions:
    return {f"{server_name}_{tool['name']}": tool for tool in server.tools if tool.get("name")}


def _without_taken(
    tools: Definitions, registry: ToolRegistry, own: Collection[str] = ()
) -> Definitions:
    """Return *tools* without those whose name another tool in *registry* has."""
    taken = {schema["name"] for schema in registry.get_schemas()}.difference(own)
    return {name: tool for name, tool in tools.items() if name not in taken}


def _note_left_out(server_name: str, listed: Definitions, offered: Definitions) -> None:
    if skipped := sorted(listed.keys() - offered.keys()):
        logger.warning("[mcp] %s: names of other tools, skipped: %s", server_name, skipped)
