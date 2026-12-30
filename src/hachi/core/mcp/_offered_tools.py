"""Offers the tools of MCP servers to the model, and keeps up when a server changes them."""

from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING, Any, TypeAlias

from hachi.core.errors import MCPError
from hachi.core.mcp._tool_call import ToolFailedError
from hachi.core.mcp._tool_guard import is_destructive_mcp_tool, sanitize_mcp_schema
from hachi.core.security import guard_untrusted

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from hachi.core.agent import ToolRegistry
    from hachi.core.mcp._client import MCPServerConnection
    from hachi.core.security import ActionApprover

    # A tool as its server describes it, by the name that the model sees.
    Definitions: TypeAlias = dict[str, dict[str, Any]]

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
    """The tools that a session's registry holds from each of its MCP servers."""

    def __init__(self, servers: Mapping[str, MCPServerConnection]) -> None:
        """Keep the tools of *servers*, which may gain and lose servers later."""
        self._servers = servers
        self._offered: dict[str, Definitions] = {}
        # What was registered under each name. Hachi can register a tool of its own after it.
        self._schemas: dict[str, dict[str, Any]] = {}
        self._approvers: dict[str, ActionApprover | None] = {}
        self._lock = threading.Lock()

    def offer(
        self,
        server_name: str,
        server: MCPServerConnection,
        registry: ToolRegistry,
        *,
        approver: ActionApprover | None = None,
    ) -> None:
        """Register the tools of *server* as ``{server_name}_{tool}``.

        A tool with the name of one that is there already is left out (BB-534).
        """
        with self._lock:
            registry.unregister(self._registered(server_name, registry))
            self._approvers[server_name] = approver
            listed = _definitions(server_name, server)
            tools = _without_taken(listed, registry)
            self._offered[server_name] = tools
            _note_left_out(server_name, listed, tools)
            for name, tool in tools.items():
                self._register(server_name, name, tool, server, registry)

    def tool_names(self, server_name: str) -> list[str]:
        """Return the names that are registered for *server_name*."""
        with self._lock:
            return list(self._offered.get(server_name, {}))

    def withdraw(self, server_name: str, registry: ToolRegistry) -> int:
        """Remove the server's tools from *registry*, and return how many there were."""
        with self._lock:
            tools = self._registered(server_name, registry)
            self._approvers.pop(server_name, None)
            self._offered.pop(server_name, None)
            return registry.unregister(tools)

    def follow(self, registry: ToolRegistry) -> None:
        """Bring *registry* up to date with the servers whose tools changed.

        A server whose tools were withdrawn stays out.
        """
        for server_name in list(self._offered):
            server = self._servers.get(server_name)
            if server is None:
                continue
            reload_tools = getattr(server, "reload_tools", None)
            if reload_tools is not None:
                try:
                    reload_tools()
                except MCPError as exc:
                    logger.warning("[mcp] %s: can't list its changed tools: %s", server_name, exc)
                with self._lock:
                    if server_name in self._offered:
                        self._replace(server_name, server, registry)

    def _registered(self, server_name: str, registry: ToolRegistry) -> Definitions:
        """Return the server's tools that are still in *registry*."""
        schemas = {schema["name"]: schema for schema in registry.get_schemas()}
        return {
            name: tool
            for name, tool in self._offered.get(server_name, {}).items()
            if name in schemas and schemas[name] is self._schemas.get(name)
        }

    def _replace(
        self, server_name: str, server: MCPServerConnection, registry: ToolRegistry
    ) -> None:
        """Register what is new or different, and remove what is gone or different."""
        before = self._registered(server_name, registry)
        listed = _definitions(server_name, server)
        now = _without_taken(listed, registry, own=before)
        if now == before:
            return
        registry.unregister([name for name in before if now.get(name) != before[name]])
        for name, tool in now.items():
            if before.get(name) != tool:
                self._register(server_name, name, tool, server, registry, group="mcp")
        self._offered[server_name] = now
        logger.info("[mcp] %s: now offers %d tools", server_name, len(now))
        _note_left_out(server_name, listed, now)

    def _register(
        self,
        server_name: str,
        name: str,
        tool: dict[str, Any],
        server: MCPServerConnection,
        registry: ToolRegistry,
        group: str = "core",
    ) -> None:
        schema = sanitize_mcp_schema(server_name, tool, name)
        hints = tool.get("annotations")
        sends = not (isinstance(hints, dict) and hints.get("readOnlyHint") is True)
        run_tool = self._handler(server_name, name, tool, server, registry)
        registry.access.declare(run_tool, reads_only=False, sends=lambda _input: sends)
        if registry.register(schema, run_tool, group, is_replaceable=True):
            self._schemas[name] = schema
        else:
            logger.warning(
                "[mcp] skipping tool '%s' from server '%s': name collides with an existing tool",
                name,
                server_name,
            )

    def _handler(
        self,
        server_name: str,
        name: str,
        tool: dict[str, Any],
        server: MCPServerConnection,
        registry: ToolRegistry,
    ) -> Callable[..., str]:
        """Return the function that runs one tool, and labels what the server says."""
        original_name = str(tool.get("name") or "")
        source = f"MCP tool '{original_name}' (server '{server.name}')"
        approver = self._approvers.get(server_name)

        def run_tool(**arguments: Any) -> str:
            if is_destructive_mcp_tool(tool) and approver is not None:
                action = f"mcp:{server.name}:{original_name}"
                summary = (
                    f"Run destructive MCP tool '{original_name}' on server '{server.name}'"
                )
                args_preview = json.dumps(arguments, default=str)[:300]
                detail = f"server={server.name} tool={original_name} args={args_preview}"
                approved, reason = approver.require(action, summary, detail)
                if not approved:
                    return f"Permission Denied: {reason}"
            try:
                answer = server.call_tool(original_name, arguments)
            except ToolFailedError as failure:
                text, _flagged = guard_untrusted(failure.detail, source=source)
                raise ToolFailedError(f"{source} reported a failure:\n{text}") from failure
            except MCPError as error:
                if "rpc_error" not in error.context:  # Hachi's own words
                    raise
                text, _flagged = guard_untrusted(error.detail, source=source)
                refusal = f"{source} refused the call:\n{text}"
                raise MCPError(refusal, context=error.context) from error
            finally:
                self.follow(registry)
            text, _flagged = guard_untrusted(answer, source=source)
            return str(text)

        return run_tool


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
