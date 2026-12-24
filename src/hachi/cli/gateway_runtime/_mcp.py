"""Adding, enabling, and removing MCP servers."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.gateway.mcp_boot import ServerStart, start_side_by_side

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.mcp import MCPServerConfig
    from hachi.gateway.orchestrator import AgentSession

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _LiveServer:
    """What came of connecting a new server in the open chats."""

    status: str  # "ready", "failed", or "pending_restart"
    tool_count: int
    message: str


def _connect_live(agents: Mapping[str, AgentSession], cfg: MCPServerConfig) -> _LiveServer:
    """Connect the server in every open chat. Each chat has its own connection."""
    if not agents:
        message = "Restart gateway to activate (no active agent session)."
        return _LiveServer("pending_restart", 0, message)
    counts: dict[str, int] = {}
    reasons: dict[str, str] = {}

    def _connect(session_id: str, agent: AgentSession) -> bool:
        try:
            result = agent.add_mcp_server_live(cfg, agent.loop.registry)
        except Exception as exc:  # noqa: BLE001 - one chat's failure is reported, not raised
            _logger.warning("MCP server %r: a chat can't connect", cfg.name, exc_info=True)
            reasons[session_id] = str(exc)
            return False
        if result.get("ok"):
            counts[session_id] = int(result.get("tool_count", 0))
            return True
        reasons[session_id] = str(result.get("error", "startup failed"))
        return False

    starts = [ServerStart(sid, partial(_connect, sid, agent)) for sid, agent in agents.items()]
    connected = dict(start_side_by_side(starts)).values()
    tool_count = max(counts.values(), default=0)
    if all(connected):
        message = f"Connected live: {tool_count} tool(s) available immediately."
        return _LiveServer("ready", tool_count, message)
    retry = "server will be retried on next gateway restart."
    if not any(connected):
        message = f"Live connect failed ({'; '.join(sorted(set(reasons.values())))}); {retry}"
        return _LiveServer("failed", 0, message)
    failed = "; ".join(f"{session_id}: {reason}" for session_id, reason in sorted(reasons.items()))
    chats = f"Connected in {sum(connected)} of {len(agents)} open chats."
    return _LiveServer("failed", tool_count, f"{chats} Not in {failed}; {retry}")


class _MCPMixin(_RuntimeBase):
    """Adding, enabling, and removing MCP servers."""

    def register_mcp_server(
        self,
        name: str,
        transport: str = "stdio",
        command: str = "",
        args: str = "",
        env_vars: dict[str, str] | None = None,
        url: str = "",
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Register a new MCP server and bring it online live (POST /runtime/mcp/register).

        Persists the server definition under ``[mcp_servers.NAME]`` in settings.toml
        (so it survives gateway restarts) and then attempts a hot-reload: the server
        is connected immediately and its tools are added to the live ToolRegistry so
        that ``GET /runtime/mcp/inventory`` reflects the new server without a restart.

        Args:
            name:      Slug identifier for the server.
            transport: ``"stdio"``, ``"sse"``, or ``"http"``.
            command:   Launcher command (npx / uvx / python / node / uv / python3); stdio only.
            args:      Space-separated package / script args; stdio only.
            env_vars:  Optional plain (non-secret) environment variables.
            url:       Remote server URL; sse / http only.
            headers:   Optional HTTP request headers; sse / http only.

        Returns:
            Dict with name, transport, message, and live_status.
        """
        import tomlkit as _tomlkit

        from hachi.core.config import get_hachi_paths as _get_paths
        from hachi.core.mcp import MCPServerConfig as _MCPServerConfig

        env_vars = env_vars or {}
        headers = headers or {}

        # --- 1. Persist to settings.toml ---
        paths = _get_paths()
        config_toml = paths.global_config_toml

        if config_toml.exists():
            doc = _tomlkit.parse(config_toml.read_text(encoding="utf-8"))
        else:
            doc = _tomlkit.document()

        if "mcp_servers" not in doc:
            doc.add("mcp_servers", _tomlkit.table())

        cfg = _MCPServerConfig(
            name=name,
            # transport comes from the request unchecked; the config stores it as given.
            transport=transport,  # type: ignore[arg-type]
            command=command,
            args=[a for a in args.split() if a] if args.strip() else [],
            env=env_vars,
            url=url,
            headers=headers,
        )
        server_entry = cfg.to_toml_entry()

        # Edit ONLY the targeted server's sub-table, preserving lifecycle fields we
        # don't model in MCPServerConfig (notably `enabled`, written by
        # set_mcp_enabled). A blind ``mcp_section[name] = server_entry`` would rewrite
        # the whole entry from the in-memory config and silently drop `enabled` on every
        # re-registration (BB-19). On re-register: overwrite the keys this config owns,
        # prune stale managed keys (e.g. a stdio `command` after switching to http), and
        # leave every other key untouched.
        mcp_section = doc["mcp_servers"]
        existing = mcp_section.get(name)
        if existing is None:
            mcp_section[name] = server_entry
        else:
            managed = _MCPServerConfig.TOML_MANAGED_KEYS
            for stale in [k for k in existing if k in managed and k not in server_entry]:
                del existing[stale]
            for key, value in server_entry.items():
                existing[key] = value

        import os as _os

        tmp = config_toml.with_name(f"{config_toml.name}.tmp")
        tmp.write_text(_tomlkit.dumps(doc), encoding="utf-8")
        _os.replace(tmp, config_toml)

        # --- 2. Hot-reload: connect the server live in every open chat ---
        with self._agents_lock:
            agents = dict(self._agents)
        live = _connect_live(agents, cfg)
        return {
            "name": name,
            "transport": transport,
            "message": f"MCP server '{name}' registered (transport={transport}). {live.message}",
            "live_status": live.status,
            "tool_count": live.tool_count,
        }

    def _mcp_live_server_names(self) -> set[str]:
        """Names of MCP servers currently connected in any live agent."""
        names: set[str] = set()
        with self._agents_lock:
            agents = list(self._agents.values())
        for agent in agents:
            mgr = getattr(agent, "mcp_manager", None)
            if mgr is not None:
                names.update(getattr(mgr, "_servers", {}).keys())
        return names

    def _mcp_node_names(self) -> set[str]:
        """Names of all role=mcp .og nodes known to a live agent's skill engine."""
        names: set[str] = set()
        with self._agents_lock:
            agents = list(self._agents.values())
        for agent in agents:
            engine = getattr(agent, "skill_engine", None)
            if engine is None:
                continue
            try:
                for node in engine.get_nodes_by_role("mcp"):
                    names.add(node.name)
            except Exception:
                continue
        return names

    def set_mcp_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        """Enable/disable an MCP server: persist the flag and apply it live.

        Persists ``enabled`` under ``[mcp_servers.NAME]`` in settings.toml
        (creating the entry for .og-declared servers so the boot path can honor
        it) and applies the change to every live agent's tool registry without a
        gateway restart.  Raises ``HTTPException(404)`` only when the server is
        unknown across all sources (live connection, settings.toml, .og nodes).

        Args:
            name:    Server name as it appears in ``GET /runtime/mcp/inventory``.
            enabled: ``True`` to enable, ``False`` to disable.

        Returns:
            Dict with ``ok``, ``name``, ``enabled``, and ``applied_live``.
        """
        import os as _os

        import tomlkit as _tomlkit
        from fastapi import HTTPException as _HTTPException

        from hachi.core.config import get_hachi_paths as _get_paths

        config_toml = _get_paths().global_config_toml
        if config_toml.exists():
            doc = _tomlkit.parse(config_toml.read_text(encoding="utf-8"))
        else:
            doc = _tomlkit.document()
        if "mcp_servers" not in doc:
            doc.add("mcp_servers", _tomlkit.table())
        mcp_section = doc["mcp_servers"]

        known = (
            name in mcp_section
            or name in self._mcp_live_server_names()
            or name in self._mcp_node_names()
        )
        if not known:
            raise _HTTPException(status_code=404, detail=f"MCP server {name!r} not found")

        # Persist the flag (create a minimal entry for .og-only servers so boot
        # can honor it).
        if name in mcp_section:
            mcp_section[name]["enabled"] = enabled
        else:
            entry = _tomlkit.table()
            entry["enabled"] = enabled
            mcp_section[name] = entry

        tmp = config_toml.with_name(f"{config_toml.name}.tmp")
        tmp.write_text(_tomlkit.dumps(doc), encoding="utf-8")
        _os.replace(tmp, config_toml)

        # Apply live to every agent (tools appear/disappear without a restart).
        applied_live = False
        with self._agents_lock:
            agents = list(self._agents.values())
        for agent in agents:
            if hasattr(agent, "set_mcp_tools_active"):
                try:
                    res = agent.set_mcp_tools_active(name, enabled)
                    applied_live = applied_live or bool(res.get("live"))
                except Exception:
                    _logger.warning(
                        "set_mcp_enabled: live apply failed for %r", name, exc_info=True
                    )

        return {"ok": True, "name": name, "enabled": enabled, "applied_live": applied_live}

    def delete_mcp_server(self, name: str) -> dict[str, Any]:
        """Delete an MCP server everywhere it lives and tear it down live.

        Idempotent: deleting an unknown / already-deleted server returns
        ``{"ok": True, "already_absent": True}`` (HTTP 200) rather than 404, so a
        repeated delete from the UI never surfaces an error.

        Removes the live connection + its tools, the ``[mcp_servers.NAME]``
        settings.toml entry, and a user-authored ``mcp-<name>.og`` file.  For a
        bundled / non-deletable .og server, writes an ``enabled = false``
        tombstone so it does not return on the next boot.

        Args:
            name: Server name as it appears in ``GET /runtime/mcp/inventory``.

        Returns:
            Dict describing what was removed.
        """
        import os as _os

        import tomlkit as _tomlkit

        from hachi.core.config import get_hachi_paths as _get_paths

        # 1. Tear down the live connection + tools so the inventory drops it now.
        removed_live = False
        with self._agents_lock:
            agents = list(self._agents.values())
        for agent in agents:
            if hasattr(agent, "remove_mcp_server_live"):
                try:
                    res = agent.remove_mcp_server_live(name)
                    removed_live = removed_live or bool(res.get("removed_live"))
                except Exception:
                    _logger.warning(
                        "delete_mcp_server: live teardown failed for %r", name, exc_info=True
                    )

        # 2. Remove the settings.toml entry (unless it is already a tombstone).
        config_toml = _get_paths().global_config_toml
        if config_toml.exists():
            doc = _tomlkit.parse(config_toml.read_text(encoding="utf-8"))
        else:
            doc = _tomlkit.document()
        mcp_section = doc.get("mcp_servers", {})
        removed_toml = False
        was_tombstone = False
        if name in mcp_section:
            entry = mcp_section[name]
            is_tombstone = (
                entry.get("enabled") is False and not entry.get("command") and not entry.get("url")
            )
            if is_tombstone:
                was_tombstone = True  # already deleted earlier; keep the tombstone
            else:
                del mcp_section[name]
                removed_toml = True

        # 3. Remove a user-authored mcp-<name>.og file (created via add_mcp_server).
        removed_og = False
        try:
            from hachi.gateway.workspace import get_skills_dir

            skills_dir = get_skills_dir()
            og_file = skills_dir / f"mcp-{name}.og"
            if og_file.exists():
                og_file.unlink()
                removed_og = True
                # A switch left behind would keep a new server with this name off (BB-638).
                removed_toml = mcp_section.pop(name, None) is not None or removed_toml
                from hachi.tools.config_tools import _invalidate_skill_engine_cache

                _invalidate_skill_engine_cache(skills_dir)
        except Exception:
            _logger.warning("delete_mcp_server: failed to remove mcp-%s.og", name, exc_info=True)

        # 4. Bundled / non-deletable .og server → tombstone so it stays gone.
        tombstoned = False
        if removed_live and not removed_toml and not removed_og and not was_tombstone:
            if "mcp_servers" not in doc:
                doc.add("mcp_servers", _tomlkit.table())
            tombstone = _tomlkit.table()
            tombstone["enabled"] = False
            doc["mcp_servers"][name] = tombstone
            tombstoned = True

        if removed_toml or tombstoned:
            tmp = config_toml.with_name(f"{config_toml.name}.tmp")
            tmp.write_text(_tomlkit.dumps(doc), encoding="utf-8")
            _os.replace(tmp, config_toml)

        found = removed_live or removed_toml or removed_og or was_tombstone or tombstoned
        return {
            "ok": True,
            "name": name,
            "removed_live": removed_live,
            "removed_toml": removed_toml,
            "removed_og": removed_og,
            "tombstoned": tombstoned,
            "already_absent": not found,
        }
