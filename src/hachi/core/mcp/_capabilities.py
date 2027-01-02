"""MCP client helpers for resources/list, resources/read, prompts/list, and prompts/get."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from hachi.core.errors import HachiError
from hachi.core.security import guard_untrusted


class MCPCapabilityError(HachiError):
    """Raised when an MCP resource or prompt RPC fails or returns a malformed payload."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="mcp.capability_error", http_status=502)


class MCPRpcClient(Protocol):
    """Minimal JSON-RPC request interface implemented by ``MCPServerConnection``."""

    name: str

    def _send_request(self, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """Send one JSON-RPC request and return its decoded response."""


@dataclass(frozen=True)
class MCPResource:
    """One resource descriptor returned by ``resources/list``."""

    uri: str
    name: str
    description: str = ""
    mime_type: str = ""
    size: int | None = None


@dataclass(frozen=True)
class MCPResourceContent:
    """One content block returned by ``resources/read``."""

    uri: str
    mime_type: str = ""
    text: str | None = None
    blob_base64: str | None = None


@dataclass(frozen=True)
class MCPPromptArgument:
    """One argument declaration on an MCP prompt."""

    name: str
    description: str = ""
    required: bool = False


@dataclass(frozen=True)
class MCPPrompt:
    """One prompt template descriptor returned by ``prompts/list``."""

    name: str
    description: str = ""
    arguments: tuple[MCPPromptArgument, ...] = ()


@dataclass(frozen=True)
class MCPPromptMessage:
    """One rendered message returned by ``prompts/get``."""

    role: str
    content_type: str
    text: str


@dataclass(frozen=True)
class MCPPromptResult:
    """Rendered prompt response from ``prompts/get``."""

    description: str
    messages: tuple[MCPPromptMessage, ...]


def _extract_result(
    connection: MCPRpcClient, method: str, params: dict[str, Any]
) -> dict[str, Any]:
    response = connection._send_request(method, params)
    if response is None:
        raise MCPCapabilityError(f"MCP server {connection.name!r} did not respond to {method}.")
    if "error" in response:
        err = response["error"]
        detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        raise MCPCapabilityError(f"MCP server {connection.name!r} rejected {method}: {detail}")
    result = response.get("result")
    if not isinstance(result, dict):
        raise MCPCapabilityError(
            f"MCP server {connection.name!r} returned an invalid result for {method}."
        )
    return result


def list_resources(
    connection: MCPRpcClient, *, cursor: str | None = None
) -> tuple[list[MCPResource], str | None]:
    """Call ``resources/list`` on an MCP server connection."""
    params: dict[str, Any] = {"cursor": cursor} if cursor else {}
    result = _extract_result(connection, "resources/list", params)
    raw_items = result.get("resources")
    items: list[MCPResource] = []
    if isinstance(raw_items, list):
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            uri = str(entry.get("uri") or "").strip()
            name = str(entry.get("name") or uri).strip()
            if not uri:
                continue
            raw_size = entry.get("size")
            items.append(
                MCPResource(
                    uri=uri,
                    name=name,
                    description=str(entry.get("description") or ""),
                    mime_type=str(entry.get("mimeType") or ""),
                    size=int(raw_size) if isinstance(raw_size, int) else None,
                )
            )
    raw_cursor = result.get("nextCursor")
    next_cursor = str(raw_cursor) if isinstance(raw_cursor, str) and raw_cursor else None
    return items, next_cursor


def read_resource(
    connection: MCPRpcClient,
    uri: str,
    *,
    guard_content: bool = True,
) -> list[MCPResourceContent]:
    """Call ``resources/read`` and frame untrusted text content by default."""
    cleaned_uri = uri.strip()
    if not cleaned_uri:
        raise MCPCapabilityError("Resource URI must not be empty.")
    result = _extract_result(connection, "resources/read", {"uri": cleaned_uri})
    raw_contents = result.get("contents")
    if not isinstance(raw_contents, list):
        raise MCPCapabilityError("MCP resources/read response is missing 'contents' list.")
    contents: list[MCPResourceContent] = []
    for entry in raw_contents:
        if not isinstance(entry, dict):
            continue
        item_uri = str(entry.get("uri") or cleaned_uri)
        mime_type = str(entry.get("mimeType") or "")
        raw_text = entry.get("text")
        text: str | None = None
        if isinstance(raw_text, str):
            text = (
                guard_untrusted(raw_text, source=f"mcp:{connection.name} resource:{item_uri}")[0]
                if guard_content
                else raw_text
            )
        raw_blob = entry.get("blob")
        blob = str(raw_blob) if isinstance(raw_blob, str) and raw_blob else None
        contents.append(
            MCPResourceContent(uri=item_uri, mime_type=mime_type, text=text, blob_base64=blob)
        )
    return contents


def list_prompts(
    connection: MCPRpcClient, *, cursor: str | None = None
) -> tuple[list[MCPPrompt], str | None]:
    """Call ``prompts/list`` on an MCP server connection."""
    params: dict[str, Any] = {"cursor": cursor} if cursor else {}
    result = _extract_result(connection, "prompts/list", params)
    raw_prompts = result.get("prompts")
    prompts: list[MCPPrompt] = []
    if isinstance(raw_prompts, list):
        for entry in raw_prompts:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            raw_args = entry.get("arguments")
            args = (
                [
                    MCPPromptArgument(
                        name=str(arg["name"]),
                        description=str(arg.get("description") or ""),
                        required=bool(arg.get("required", False)),
                    )
                    for arg in raw_args
                    if isinstance(arg, dict) and arg.get("name")
                ]
                if isinstance(raw_args, list)
                else []
            )
            prompts.append(
                MCPPrompt(
                    name=name,
                    description=str(entry.get("description") or ""),
                    arguments=tuple(args),
                )
            )
    raw_cursor = result.get("nextCursor")
    next_cursor = str(raw_cursor) if isinstance(raw_cursor, str) and raw_cursor else None
    return prompts, next_cursor


def get_prompt(
    connection: MCPRpcClient,
    name: str,
    arguments: dict[str, str] | None = None,
    *,
    guard_content: bool = True,
) -> MCPPromptResult:
    """Call ``prompts/get`` and frame untrusted prompt text by default."""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise MCPCapabilityError("Prompt name must not be empty.")
    params: dict[str, Any] = {"name": cleaned_name}
    if arguments:
        params["arguments"] = dict(arguments)
    result = _extract_result(connection, "prompts/get", params)
    raw_messages = result.get("messages")
    if not isinstance(raw_messages, list):
        raise MCPCapabilityError("MCP prompts/get response is missing 'messages' list.")
    messages: list[MCPPromptMessage] = []
    for entry in raw_messages:
        if not isinstance(entry, dict):
            continue
        role = str(entry.get("role") or "user")
        content = entry.get("content")
        content_type, raw_text = _extract_message_text(content)
        rendered = (
            guard_untrusted(raw_text, source=f"mcp:{connection.name} prompt:{cleaned_name}")[0]
            if guard_content and raw_text
            else raw_text
        )
        messages.append(MCPPromptMessage(role=role, content_type=content_type, text=rendered))
    return MCPPromptResult(
        description=str(result.get("description") or ""),
        messages=tuple(messages),
    )


def _extract_message_text(content: object) -> tuple[str, str]:
    if isinstance(content, str):
        return "text", content
    if isinstance(content, dict):
        ctype = str(content.get("type") or "text")
        if isinstance(content.get("text"), str):
            return ctype, content["text"]
        resource = content.get("resource")
        if isinstance(resource, dict) and isinstance(resource.get("text"), str):
            return ctype, resource["text"]
    return "unknown", ""
