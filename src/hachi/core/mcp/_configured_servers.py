"""The MCP servers that a new session starts, wherever they are saved."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit

from hachi.core.mcp._client import MCPServerConfig

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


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
    return ConfiguredServer(
        name=node.name,
        command=str(node.config.get("command", "")),
        args=str(node.config.get("args", "")),
        url=_without_secrets(str(node.config.get("url", ""))),
        env_names=tuple(k.removeprefix("env_") for k in node.config if k.startswith("env_")),
        enabled=bool(entry.get("enabled", True)),
    )


def _from_settings(name: str, entry: dict[str, Any]) -> ConfiguredServer:
    config = MCPServerConfig.from_toml_entry(name, entry)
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
