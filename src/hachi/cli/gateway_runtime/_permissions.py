"""Capabilities, limits, allowed folders and commands, and always-allow rules."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.core.config import (
    InvalidCostCapError,
    load_effective_config,
    parse_cost_cap,
    permissions_in_force,
    write_global_config,
)
from hachi.core.security import GrantError, GrantKind, describe_access, grant, revoke
from hachi.gateway.control_plane import GatewayProtocolError
from hachi.gateway.workspace import get_permissions_file
from hachi.tools.keyword_memory_tools import save_fact


def _read_cap(payload: dict[str, Any], field: str) -> float | None:
    """Return the cap that a limits update sets, or ``None`` when it leaves the cap alone.

    Raises:
        GatewayProtocolError: The value isn't a finite number of zero or more.
    """
    value = payload.get(field)
    if value is None:
        return None
    try:
        return parse_cost_cap(value, field)
    except InvalidCostCapError as exc:
        raise GatewayProtocolError(str(exc)) from exc


def _require_text(value: str, field: str) -> str:
    text = value.strip()
    if not text:
        raise GatewayProtocolError(f"{field} cannot be empty")
    return text


class _PermissionsMixin(_RuntimeBase):
    """Capabilities, limits, allowed folders and commands, and always-allow rules."""

    def set_capability_enabled(self, cap_id: str, enabled: bool) -> dict[str, Any]:
        """Toggle a capability on/off and persist to global config (PUT /capabilities/{id}/enabled).

        Mirrors update_permissions: load config, mutate, write, return result.
        """
        config = load_effective_config()
        if cap_id not in config.capabilities:
            raise GatewayProtocolError(f"unknown capability '{cap_id}'")
        config.capabilities[cap_id].enabled = bool(enabled)
        write_global_config(config)
        return {
            "id": cap_id,
            "enabled": bool(enabled),
            "configured": bool(config.capabilities[cap_id].configured),
        }

    def add_memory_fact(self, group: str, text: str) -> dict[str, Any]:
        """Add a fact to a memory group (POST /memory/facts).

        A ``core_memory`` fact goes to the workspace facts, and a ``user_profile`` or
        ``agent_profile`` fact to that profile, through the session's memory provider.

        Args:
            group: One of core_memory, user_profile, agent_profile.
            text:  Plain-text fact to persist.

        Returns:
            Dict with the fact's ``id``, or an empty id and an ``error`` that says why
            it wasn't saved.
        """
        if not text.strip():
            raise GatewayProtocolError("text cannot be empty")
        if group not in self._MEMORY_GROUPS:
            raise GatewayProtocolError(
                f"group must be one of: {', '.join(sorted(self._MEMORY_GROUPS))}"
            )
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"id": "", "error": "no active session"}
        return save_fact(agent.memory_provider, text.strip(), category=group)

    def update_limits(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist per-task and daily spend caps to global config (PUT /config/limits).

        Reads the existing config, updates limits.max_turn_cost_usd (frontend:
        ``per_task_cap_usd``) and limits.max_daily_cost_usd (frontend: ``daily_cap_usd``),
        writes back, and returns the updated config dump.

        Args:
            payload: Dict with optional ``per_task_cap_usd`` and ``daily_cap_usd`` (float, USD).
                Zero removes a cap, and a missing or null one is left as it is.

        Returns:
            Updated config dict.

        Raises:
            GatewayProtocolError: A cap is negative, infinite, or not a number.
        """
        per_task = _read_cap(payload, "per_task_cap_usd")
        daily = _read_cap(payload, "daily_cap_usd")

        config = load_effective_config()
        if per_task is not None:
            config.limits.max_turn_cost_usd = per_task or None
        if daily is not None:
            # max_daily_cost_usd is the rolling calendar-day cap; distinct from
            # max_session_cost_usd which caps a single conversation session.
            config.limits.max_daily_cost_usd = daily or None

        write_global_config(config)
        return config.model_dump(mode="python", exclude_none=True)

    def add_allowed_folder(self, folder_path: str) -> dict[str, Any]:
        """Allow a folder in device-permissions.og.

        Args:
            folder_path: The path to add. It is expanded and resolved.

        Returns:
            Dict in the shape of ``AllowedFolderResponse``.
        """
        path = _require_text(folder_path, "path")
        return {"path": str(Path(path).expanduser().resolve())} | self._change_access(
            grant, "folder", path
        )

    def add_allowed_command(self, command: str) -> dict[str, Any]:
        """Allow a command in device-permissions.og."""
        name = _require_text(command, "command")
        return {"command": name} | self._change_access(grant, "command", name)

    def remove_allowed_folder(self, folder_path: str) -> dict[str, Any]:
        """Remove a folder from the allowed ones in device-permissions.og."""
        path = _require_text(folder_path, "path")
        return {"path": path} | self._change_access(revoke, "folder", path)

    def remove_allowed_command(self, command: str) -> dict[str, Any]:
        """Remove a command from the allowed ones in device-permissions.og."""
        name = _require_text(command, "command")
        return {"command": name} | self._change_access(revoke, "command", name)

    def _change_access(
        self, change: Callable[[Path, GrantKind, str], bool], kind: GrantKind, item: str
    ) -> dict[str, Any]:
        """Apply a change of the granted folders or commands, also to the open chats."""
        permissions_file = get_permissions_file()
        if not permissions_file.exists():
            raise GatewayProtocolError("device-permissions.og not found. Run `hachi setup` first.")
        try:
            is_modified = change(permissions_file, kind, item)
        except GrantError as exc:
            raise GatewayProtocolError(str(exc)) from exc
        if is_modified:
            self._reload_agents()  # An open chat has the rules from when it started.
        granted = describe_access(permissions_in_force(permissions_file).gate)
        return {"ok": True, "modified": is_modified, "granted": asdict(granted)}

    def add_always_allow(self, session_id: str, request: str, action: str) -> dict[str, Any]:
        """Persist a standing always-allow rule to the global config.

        Writes the rule to a TOML config section so it survives gateway restart.
        The rule is a (request, action) pair; on boot the PermissionGate checks
        this list before prompting.

        Args:
            session_id: The session making the request ("current" = any active session).
            request:    The resource/tool being requested (e.g. a filesystem path).
            action:     The operation (e.g. "read", "write", "execute").

        Returns:
            Dict with ok=True and the persisted rule.
        """
        import tomlkit as _tomlkit

        from hachi.core.config import get_hachi_paths as _get_paths

        req = request.strip()
        act = action.strip()
        if not req or not act:
            raise GatewayProtocolError("request and action cannot be empty")

        paths = _get_paths()
        config_toml = paths.global_config_toml

        if config_toml.exists():
            doc = _tomlkit.parse(config_toml.read_text(encoding="utf-8"))
        else:
            doc = _tomlkit.document()

        # Store rules under [always_allow] as a list of {request, action} tables.
        if "always_allow" not in doc:
            doc["always_allow"] = _tomlkit.array()

        rules = list(doc.get("always_allow") or [])
        # Idempotent: don't add duplicates.
        for rule in rules:
            if isinstance(rule, dict) and rule.get("request") == req and rule.get("action") == act:
                return {"ok": True, "request": req, "action": act, "already_existed": True}

        new_rule: dict[str, Any] = {"request": req, "action": act}
        rules.append(new_rule)
        doc["always_allow"] = rules

        tmp = config_toml.with_name(f"{config_toml.name}.tmp")
        tmp.write_text(_tomlkit.dumps(doc), encoding="utf-8")
        import os as _os

        _os.replace(tmp, config_toml)

        return {"ok": True, "request": req, "action": act, "already_existed": False}
