"""The MCP servers that a new session starts, wherever they are saved."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit

from hachi.core.mcp._client import MCPServerConfig, TransportKind, _split_args

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

_VALID_TRANSPORTS: frozenset[str] = frozenset({"stdio", "sse", "http"})


class _SkillNode(Protocol):
    """An ``.og`` node with the role ``mcp``."""

    name: str
    config: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ConfiguredServer:
    """What a person may see of a server's configuration. It holds no secret values."""

    name: str
    command: str
    args: str
    url: str
    env_names: tuple[str, ...]
    enabled: bool


def _optional_float(raw: object) -> float | None:
    """Parse an optional float value, returning ``None`` when absent or invalid."""
    if raw is None:
        return None
    try:
        return float(str(raw))
    except (TypeError, ValueError):
        return None


def config_from_node(node: _SkillNode) -> MCPServerConfig:
    """Build an :class:`MCPServerConfig` from a ``role=mcp`` ``.og`` node.

    Reuses :func:`_split_args` so both list-valued ``args`` and Windows command
    strings are parsed consistently. Raises :exc:`ValueError` on an unknown
    transport or when the required ``command`` (stdio) or ``url`` (sse/http)
    is missing.

    Args:
        node: An ``OGNode`` with ``role="mcp"``.

    Returns:
        A validated :class:`MCPServerConfig` ready for :class:`MCPManager`.

    Raises:
        ValueError: If the transport is unknown or the endpoint/command is missing.
    """
    raw = node.config or {}
    raw_transport = str(raw.get("transport", "stdio")).strip()
    if raw_transport not in _VALID_TRANSPORTS:
        raise ValueError(f"Unknown transport {raw_transport!r} for MCP server {node.name!r}")
    transport: TransportKind = raw_transport  # type: ignore[assignment]

    env = {k.removeprefix("env_"): str(v) for k, v in raw.items() if k.startswith("env_")}
    headers = {k.removeprefix("header_"): str(v) for k, v in raw.items() if k.startswith("header_")}
    boot_timeout = _optional_float(raw.get("boot_timeout_seconds"))
    req_timeout = _optional_float(raw.get("request_timeout_seconds"))
    request_timeout = req_timeout if req_timeout is not None else 30.0

    if transport in ("sse", "http"):
        url = str(raw.get("url", "")).strip()
        if not url:
            raise ValueError(f"No url specified for {node.name} (transport={transport})")
        return MCPServerConfig(
            name=node.name,
            transport=transport,
            url=url,
            headers=headers,
            env=env,
            boot_timeout_seconds=boot_timeout,
            request_timeout_seconds=request_timeout,
        )

    command = str(raw.get("command", "")).strip()
    if not command:
        raise ValueError(f"No command specified for {node.name}")
    args = _split_args(raw.get("args", ""))
    return MCPServerConfig(
        name=node.name,
        transport="stdio",
        command=command,
        args=args,
        env=env,
        boot_timeout_seconds=boot_timeout,
        request_timeout_seconds=request_timeout,
    )


def configured_servers(
    nodes: Iterable[_SkillNode], settings: Mapping[str, dict[str, Any]]
) -> list[ConfiguredServer]:
    """Return the servers from the skill files, then those from the settings.

    Args:
        nodes: The nodes with the role ``mcp``.
        settings: The ``[mcp_servers]`` tables by name. A skill file wins over a table with
            the same name, but a table can disable it.
    """
    servers = [_from_node(node, settings.get(node.name, {})) for node in nodes]
    in_skill_files = {server.name for server in servers}
    for name, entry in settings.items():
        # A deleted server can leave a table that only says it is disabled.
        if name not in in_skill_files and (entry.get("command") or entry.get("url")):
            servers.append(_from_settings(name, entry))
    return servers


def _from_node(node: _SkillNode, entry: dict[str, Any]) -> ConfiguredServer:
    raw_args = node.config.get("args", "")
    args_text = (
        shlex.join(str(a) for a in raw_args) if isinstance(raw_args, list) else str(raw_args)
    )
    return ConfiguredServer(
        name=node.name,
        command=str(node.config.get("command", "")),
        args=args_text,
        url=_without_secrets(str(node.config.get("url", ""))),
        env_names=tuple(k.removeprefix("env_") for k in node.config if k.startswith("env_")),
        enabled=bool(entry.get("enabled", True)),
    )


def _from_settings(name: str, entry: dict[str, Any]) -> ConfiguredServer:
    try:
        config = MCPServerConfig.from_toml_entry(name, entry)
    except (TypeError, ValueError):
        return ConfiguredServer(
            name=name,
            command=str(entry.get("command", "")),
            args=str(entry.get("args", "")),
            url=_without_secrets(str(entry.get("url", ""))),
            env_names=(),
            enabled=bool(entry.get("enabled", True)),
        )
    return ConfiguredServer(
        name=name,
        command=config.command,
        args=shlex.join(config.args),
        url=_without_secrets(config.url),
        env_names=tuple(config.env),
        enabled=bool(entry.get("enabled", True)),
    )


def _without_secrets(url: str) -> str:
    """Return *url* without the parts that often hold a key: the user and the query."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(not a valid address)"
    return parts._replace(netloc=parts.netloc.rpartition("@")[2], query="", fragment="").geturl()
