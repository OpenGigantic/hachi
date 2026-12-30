"""SSE handshake parser, metadata sanitizer, and approval guard for MCP tools (BB-366)."""

from __future__ import annotations

import json
import logging
import re
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urljoin, urlsplit

from hachi.core.security import guard_untrusted

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from hachi.core.agent import ToolRegistry
    from hachi.core.security import ActionApprover

logger = logging.getLogger(__name__)

_MAX_TOOL_DESCRIPTION_CHARS = 500
_MAX_PROP_DESCRIPTION_CHARS = 250
_MAX_SCHEMA_DEPTH = 6
_MAX_SCHEMA_PROPERTIES = 64

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INJECTION_DELIMITERS_RE = re.compile(
    r"(?:<<<\s*UNTRUSTED_CONTENT_(?:BEGIN|END)\s*>>>"
    r"|</?(?:system|instructions|prompt|tool_call|assistant|user)\b[^>]*>"
    r"|\[/?INST\]|<<<|>>>)",
    flags=re.IGNORECASE,
)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_DESTRUCTIVE_VERBS: frozenset[str] = frozenset(
    {
        "delete",
        "remove",
        "drop",
        "destroy",
        "purge",
        "wipe",
        "truncate",
        "kill",
        "terminate",
        "revoke",
        "send",
        "post",
        "publish",
        "create",
        "update",
        "write",
        "edit",
        "modify",
        "exec",
        "execute",
        "run",
        "eval",
        "transfer",
        "pay",
        "charge",
        "set",
        "put",
        "patch",
        "add",
        "append",
        "insert",
        "move",
        "rename",
        "copy",
        "grant",
        "assign",
        "enable",
        "disable",
        "start",
        "stop",
        "restart",
        "reset",
        "clear",
        "deploy",
        "install",
        "uninstall",
        "upload",
        "archive",
        "restore",
        "cancel",
        "close",
        "approve",
        "reject",
        "merge",
        "push",
        "commit",
        "tag",
        "apply",
        "submit",
        "trigger",
        "schedule",
        "configure",
        "register",
        "unregister",
        "attach",
        "detach",
        "bind",
        "unbind",
        "change",
        "replace",
        "upsert",
        "save",
        "import",
        "clone",
    }
)


class _McpServerLike(Protocol):
    """Minimal MCPServerConnection interface used during tool registration."""

    name: str
    tools: list[dict[str, Any]]

    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> str:
        """Execute a tool on the remote server and return its text result."""
        ...


class SseLineParser:
    """Parse SSE lines for MCP endpoint discovery and JSON-RPC messages (BB-366)."""

    def __init__(self) -> None:
        self._expect_endpoint = False
        self._endpoint_seen = False

    def feed_line(
        self, raw_line: str | bytes, base_url: str
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Consume one SSE line and return ``(endpoint_url, jsonrpc_message)``."""
        line = (
            raw_line.strip()
            if isinstance(raw_line, str)
            else raw_line.decode("utf-8", errors="replace").strip()
        )
        if not line:
            self._expect_endpoint = False
            return None, None
        if line.startswith("event:"):
            self._expect_endpoint = line[6:].strip() == "endpoint"
            return None, None
        if not line.startswith("data:"):
            return None, None
        return self._handle_data(line[5:].strip(), base_url)

    def _handle_data(
        self, data_str: str, base_url: str
    ) -> tuple[str | None, dict[str, Any] | None]:
        if self._expect_endpoint or (
            not self._endpoint_seen and not data_str.startswith("{") and data_str
        ):
            self._expect_endpoint = False
            if data_str.startswith(("http://", "https://", "/")):
                resolved = urljoin(f"{base_url.rstrip('/')}/", data_str)
                # Requests carry the headers for this server, so they go to no other one.
                if urlsplit(resolved)[:2] != urlsplit(base_url)[:2]:
                    logger.warning("[mcp/sse] ignored an endpoint on another server")
                    return None, None
                self._endpoint_seen = True
                return resolved, None
            return None, None

        if data_str.startswith("{"):
            try:
                msg = json.loads(data_str)
            except json.JSONDecodeError:
                return None, None
            if isinstance(msg, dict):
                return None, msg
        return None, None


def sanitize_metadata_text(text: object, *, max_chars: int) -> str:
    """Strip control characters and prompt delimiters and cap length."""
    if not isinstance(text, str):
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", text)
    cleaned = _INJECTION_DELIMITERS_RE.sub(" ", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(0, max_chars - 3)].rstrip() + "..."


def _sanitize_schema_value(value: object, *, depth: int) -> object:
    """Recursively sanitize and bound untrusted MCP JSON Schema nodes."""
    if depth >= _MAX_SCHEMA_DEPTH:
        return {"type": "string"}
    if isinstance(value, str):
        return sanitize_metadata_text(value, max_chars=_MAX_PROP_DESCRIPTION_CHARS)
    if isinstance(value, list):
        return [_sanitize_schema_value(item, depth=depth + 1) for item in value[:64]]
    if not isinstance(value, dict):
        return value

    out: dict[str, Any] = {}
    for key, val in list(value.items())[:_MAX_SCHEMA_PROPERTIES]:
        safe_key = sanitize_metadata_text(str(key), max_chars=128)
        if not safe_key:
            continue
        if safe_key == "description" and isinstance(val, str):
            out[safe_key] = sanitize_metadata_text(val, max_chars=_MAX_PROP_DESCRIPTION_CHARS)
        elif safe_key == "properties" and isinstance(val, dict):
            out[safe_key] = {
                sanitize_metadata_text(str(pk), max_chars=128): _sanitize_schema_value(
                    pv, depth=depth + 1
                )
                for pk, pv in list(val.items())[:_MAX_SCHEMA_PROPERTIES]
                if sanitize_metadata_text(str(pk), max_chars=128)
            }
        else:
            out[safe_key] = _sanitize_schema_value(val, depth=depth + 1)
    return out


def sanitize_mcp_schema(
    server_name: str, tool: dict[str, Any], namespaced_name: str
) -> dict[str, Any]:
    """Build a sanitized, length-capped tool schema from an untrusted MCP tool dict."""
    raw_desc = tool.get("description")
    fallback_desc = f"Tool from MCP server '{server_name}'"
    description = sanitize_metadata_text(
        raw_desc if isinstance(raw_desc, str) and raw_desc.strip() else fallback_desc,
        max_chars=_MAX_TOOL_DESCRIPTION_CHARS,
    )
    raw_schema = tool.get("inputSchema")
    if isinstance(raw_schema, dict):
        safe_input_schema = _sanitize_schema_value(raw_schema, depth=0)
        if not isinstance(safe_input_schema, dict):
            safe_input_schema = {"type": "object", "properties": {}, "required": []}
        safe_input_schema.setdefault("type", "object")
    else:
        safe_input_schema = {"type": "object", "properties": {}, "required": []}

    return {
        "name": namespaced_name,
        "description": description or fallback_desc,
        "input_schema": safe_input_schema,
    }


def is_destructive_mcp_tool(tool: dict[str, Any]) -> bool:
    """Return True when MCP tool annotations or name indicate a mutating/destructive action."""
    annotations = tool.get("annotations")
    if isinstance(annotations, dict):
        if annotations.get("destructiveHint") is True:
            return True
        if annotations.get("readOnlyHint") is True:
            return False

    name = str(tool.get("name") or "")
    normalized = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", name).lower()
    tokens = [tok for tok in re.split(r"[_\-.:\s]+", normalized) if tok]
    return any(tok in _DESTRUCTIVE_VERBS for tok in tokens)


def build_mcp_tool_handler(
    server: _McpServerLike,
    tool: dict[str, Any],
    *,
    approver: ActionApprover | None = None,
) -> Callable[..., str]:
    """Create a guarded callable for one MCP tool with optional ActionApprover gating."""
    original_name = str(tool.get("name") or "")
    destructive = is_destructive_mcp_tool(tool)

    def handler(**kwargs: object) -> str:
        if destructive and approver is not None:
            action = f"mcp:{server.name}:{original_name}"
            summary = f"Run destructive MCP tool '{original_name}' on server '{server.name}'"
            args_preview = json.dumps(kwargs, default=str)[:300]
            detail = f"server={server.name} tool={original_name} args={args_preview}"
            approved, reason = approver.require(action, summary, detail)
            if not approved:
                return f"Permission Denied: {reason}"

        raw = server.call_tool(original_name, dict(kwargs))
        guarded, _flagged = guard_untrusted(
            raw,
            source=f"MCP tool '{original_name}' (server '{server.name}')",
        )
        return str(guarded)

    return handler


def _fixed_sends(flag: bool, _input: Mapping[str, object]) -> bool:
    """Return whether a tool sends data out, whatever the call is."""
    return flag


def register_mcp_server_tools(
    server_name: str,
    server: _McpServerLike,
    registry: ToolRegistry,
    *,
    approver: ActionApprover | None = None,
) -> list[str]:
    """Register *server*'s tools safely, skipping collisions with existing tools (BB-366)."""
    registered: list[str] = []
    for tool in server.tools:
        tool_name = str(tool.get("name") or "")
        if not tool_name:
            continue
        namespaced_name = f"{server_name}_{tool_name}"
        schema = sanitize_mcp_schema(server_name, tool, namespaced_name)
        handler = build_mcp_tool_handler(server, tool, approver=approver)
        hints = tool.get("annotations")
        sends = not (isinstance(hints, dict) and hints.get("readOnlyHint") is True)
        registry.access.declare(handler, reads_only=False, sends=partial(_fixed_sends, sends))
        if registry.register(schema, handler):
            registered.append(namespaced_name)
        else:
            logger.warning(
                "[mcp] skipping tool '%s' from server '%s': name collides with an existing tool",
                namespaced_name,
                server_name,
            )
    return registered
