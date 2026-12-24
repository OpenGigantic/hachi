"""Permission tier sync, approver selection, and AskBefore runtime checks (BB-357)."""

from __future__ import annotations

import logging
import os
import re
import shlex
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hachi.core.security._approvals import (
    ActionApprover,
    HandlerApprover,
    PolicyApprover,
    RegistryApprover,
    get_approval_registry,
)
from hachi.core.security._permissions import (
    PermissionDecision,
    PermissionGate,
    PermissionRequest,
    generate_permissions_og,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_VALID_TIERS: frozenset[str] = frozenset({"sandbox", "guided", "unrestricted"})
_DELETE_TOOL_NAMES: frozenset[str] = frozenset({"delete_file", "remove_file", "unlink_file"})
_DELETE_CMD_STEMS: frozenset[str] = frozenset({"rm", "rmdir", "rd", "del", "erase", "remove-item"})
_EGRESS_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "send_slack_message",
        "send_discord_message",
        "send_whatsapp_message",
        "send_telegram_message",
        "send_email_digest",
        "flush_notification_digest",
    }
)
_HTTP_UPLOAD_FLAGS: frozenset[str] = frozenset(
    {
        "-d",
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-urlencode",
        "-f",
        "--form",
        "-t",
        "--upload-file",
        "--post-data",
        "--post-file",
    }
)
_HTTP_WRITE_METHODS: frozenset[str] = frozenset({"post", "put", "patch", "delete"})
_SCRIPT_SEGMENT_RE = re.compile(r"(?:&&|\|\||[;|])")


@dataclass(frozen=True)
class AskBeforePolicy:
    """Immutable per-session snapshot of the ``[permissions.ask_before]`` toggles."""

    spend_over_threshold: bool = True
    network_egress: bool = True
    delete_files: bool = True

    @classmethod
    def from_config(cls, raw: object) -> AskBeforePolicy:
        """Build an ``AskBeforePolicy`` from a config mapping or Pydantic model."""
        if isinstance(raw, cls):
            return raw
        model_dump = getattr(raw, "model_dump", None)
        if callable(model_dump):
            raw = model_dump()
        if not isinstance(raw, dict):
            return cls()
        return cls(
            spend_over_threshold=bool(raw.get("spend_over_threshold", True)),
            network_egress=bool(raw.get("network_egress", True)),
            delete_files=bool(raw.get("delete_files", True)),
        )


def read_explicit_settings_tier(config_toml: Path) -> str | None:
    """Return the tier explicitly declared in *config_toml*, or ``None`` if absent."""
    if not config_toml.exists():
        return None
    try:
        with config_toml.open("rb") as handle:
            data = tomllib.load(handle)
    except Exception:
        return None
    permissions = data.get("permissions")
    if not isinstance(permissions, dict):
        return None
    tier = str(permissions.get("tier") or "").strip().lower()
    return tier if tier in _VALID_TIERS else None


def sync_permissions_og_tier(permissions_file: Path, tier: str) -> bool:
    """Atomically rewrite *permissions_file* for *tier*, preserving custom allowed paths."""
    normalized = tier.strip().lower()
    if normalized not in _VALID_TIERS:
        return False

    custom_paths: list[str] | None = None
    if permissions_file.exists():
        try:
            existing = PermissionGate(permissions_file)
            if not existing._fs.allow_all and existing._fs.allowed_paths:
                custom_paths = [str(p) for p in existing._fs.allowed_paths]
        except Exception:
            logger.debug("Could not read existing custom paths from %s", permissions_file)

    permissions_file.parent.mkdir(parents=True, exist_ok=True)
    content = generate_permissions_og(normalized, custom_paths)
    tmp_path = permissions_file.with_suffix(".og.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, permissions_file)
    return True


def reconcile_permissions_gate(
    permissions_file: Path,
    *,
    config_tier: str,
    explicit_settings_tier: str | None,
    had_permissions_file: bool,
) -> PermissionGate:
    """Load ``PermissionGate`` and reconcile ``device-permissions.og`` when drifted.

    Rewrites ``device-permissions.og`` only when:
    - the file did not exist yet (first boot) and *config_tier* is valid, or
    - ``settings.toml`` explicitly declared *explicit_settings_tier* and it differs
      from the tier encoded in ``device-permissions.og``.

    If ``device-permissions.og`` already existed while ``settings.toml`` had no
    explicit tier, the existing ``.og`` tier is preserved so a sandbox file is
    never silently escalated to guided.
    """
    gate = PermissionGate(permissions_file)
    target_tier: str | None = None
    if not had_permissions_file and config_tier in _VALID_TIERS:
        target_tier = config_tier
    elif explicit_settings_tier in _VALID_TIERS:
        target_tier = explicit_settings_tier

    if target_tier and (not had_permissions_file or target_tier != gate.tier):
        previous_tier = gate.tier
        if sync_permissions_og_tier(permissions_file, target_tier):
            gate = PermissionGate(permissions_file)
            logger.info(
                "Reconciled device-permissions.og from tier=%r to %r",
                previous_tier,
                gate.tier,
            )
    return gate


def build_action_approver(
    tier: str,
    emit: Callable[[str, dict[str, Any]], None],
    *,
    on_permission_request: Callable[[PermissionRequest], PermissionDecision] | None = None,
    session_id: str | None = None,
) -> ActionApprover:
    """Select the session ``ActionApprover`` for TUI, gateway, or headless contexts.

    Selection priority:
    1. TUI / callback context (*on_permission_request* provided): ``HandlerApprover``.
    2. Gateway / API session (*session_id* provided): ``RegistryApprover`` bound to
       *session_id* so pending requests appear in ``/approvals``.
    3. Headless context (no handler and no session): ``PolicyApprover(tier)``.
    """
    if on_permission_request is not None:
        return HandlerApprover(on_permission_request, emit)
    if session_id is not None:
        return RegistryApprover(get_approval_registry(), emit, session_id=session_id)
    return PolicyApprover(tier)


def _tokenize_command(raw: str) -> list[str]:
    try:
        return shlex.split(raw.strip(), posix=(os.name != "nt"))
    except ValueError:
        return raw.strip().split()


def _command_stem(token: str) -> str:
    return Path(token.strip("\"'")).name.lower().removesuffix(".exe")


def _segment_deletes_files(tokens: list[str]) -> bool:
    if not tokens:
        return False
    stem = _command_stem(tokens[0])
    if stem in _DELETE_CMD_STEMS:
        return True
    if stem == "git":
        for tok in tokens[1:]:
            if not tok.startswith("-"):
                return tok.lower() in {"rm", "clean"}
    return False


def _script_deletes_files(script: str) -> bool:
    joined = (
        script.replace("\\\r\n", " ").replace("\\\n", " ").replace("`\r\n", " ").replace("`\n", " ")
    )
    for raw_line in joined.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for segment in _SCRIPT_SEGMENT_RE.split(stripped):
            if _segment_deletes_files(_tokenize_command(segment)):
                return True
    return False


def _command_sends_data(tokens: list[str]) -> bool:
    if not tokens:
        return False
    stem = _command_stem(tokens[0])
    if stem not in {"curl", "wget"}:
        return False
    expect_method = False
    for tok in tokens[1:]:
        lower = tok.lower()
        if expect_method:
            if lower in _HTTP_WRITE_METHODS:
                return True
            expect_method = False
            continue
        if lower in {"-x", "--request"}:
            expect_method = True
            continue
        flag_name = lower.split("=", 1)[0]
        if flag_name in _HTTP_UPLOAD_FLAGS or tok in {"-F", "-T"}:
            return True
    return False


def _classify_delete_action(tool_name: str, tool_input: dict[str, Any]) -> tuple[str, str] | None:
    if tool_name in _DELETE_TOOL_NAMES:
        target = str(tool_input.get("path") or tool_input.get("target") or tool_name)
        return (f"Delete file via {tool_name}: {target}", f"tool={tool_name} target={target}")
    if tool_name == "run_terminal_command":
        cmd = str(tool_input.get("command") or "")
        if _segment_deletes_files(_tokenize_command(cmd)):
            return (f"Delete files with command: {cmd[:120]}", cmd)
    if tool_name == "run_shell_script":
        script = str(tool_input.get("script") or "")
        if _script_deletes_files(script):
            first = next((ln.strip() for ln in script.splitlines() if ln.strip()), "")
            return (f"Delete files in shell script: {first[:120]}", script[:400])
    return None


def _classify_egress_action(tool_name: str, tool_input: dict[str, Any]) -> tuple[str, str] | None:
    if tool_name in _EGRESS_TOOL_NAMES:
        preview = str(
            tool_input.get("channel")
            or tool_input.get("to")
            or tool_input.get("recipient")
            or tool_input.get("text")
            or tool_name
        )[:120]
        return (f"Send data externally via {tool_name}", f"tool={tool_name} preview={preview}")
    if tool_name == "run_terminal_command":
        cmd = str(tool_input.get("command") or "")
        if _command_sends_data(_tokenize_command(cmd)):
            return (f"Send data over network: {cmd[:120]}", cmd)
    return None


def check_tool_ask_before(
    policy: AskBeforePolicy | None,
    approver: ActionApprover | None,
    tool_name: str,
    tool_input: dict[str, Any],
) -> str | None:
    """Enforce ``delete_files`` and ``network_egress`` confirmation toggles for a tool call.

    Returns:
        A ``"Permission Denied: ..."`` string if blocked, or ``None`` if allowed.
    """
    if policy is None or approver is None:
        return None

    if policy.delete_files:
        delete_info = _classify_delete_action(tool_name, tool_input)
        if delete_info is not None:
            approved, reason = approver.require("delete_files", delete_info[0], delete_info[1])
            if not approved:
                return f"Permission Denied: {reason}"

    if policy.network_egress:
        egress_info = _classify_egress_action(tool_name, tool_input)
        if egress_info is not None:
            approved, reason = approver.require("network_egress", egress_info[0], egress_info[1])
            if not approved:
                return f"Permission Denied: {reason}"

    return None


def confirm_spend_over_threshold(
    policy: AskBeforePolicy | None,
    approver: ActionApprover | None,
    *,
    turn_budget_reason: str,
    is_cost_limit: bool,
) -> tuple[bool, str]:
    """Decide whether a turn may continue after crossing its per-turn cost cap.

    Returns:
        ``(True, reason)`` when the turn is cleared to continue, or
        ``(False, reason)`` when the loop must stop at the cap.
    """
    if policy is None or not is_cost_limit:
        return (False, turn_budget_reason)
    if not policy.spend_over_threshold:
        return (True, "spend_over_threshold disabled")
    if approver is None or isinstance(approver, PolicyApprover):
        return (False, turn_budget_reason)
    approved, reason = approver.require(
        "spend_over_threshold",
        "Continue task after exceeding per-turn cost cap",
        turn_budget_reason,
    )
    if approved:
        return (True, reason)
    return (False, f"{turn_budget_reason} ({reason})")
