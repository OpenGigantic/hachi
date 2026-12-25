"""What an execution loop asks before a tool call, and before a turn goes over its cost cap.

A gateway session's permission gate and its ``ToolAccess`` already ask about commands and
tools, and they know more about a call. So a session's loop asks only about spending, and
``check_tool_ask_before`` is for a loop whose registry has neither.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.security._approvals import SPEND_ACTION, PolicyApprover
from hachi.core.security._ask_before import describe_call

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.security._approvals import ActionApprover
    from hachi.core.security._ask_before import AskBeforePolicy

_DELETE_ACTION = "delete_files"
_EGRESS_ACTION = "network_egress"
_COMMAND_INPUTS = {"run_terminal_command": "command", "run_shell_script": "script"}
_DELETING_TOOLS = frozenset({"delete_file", "remove_file", "unlink_file"})
_SENDING_TOOLS = frozenset(
    {
        "send_slack_message",
        "send_discord_message",
        "send_whatsapp_message",
        "send_telegram_message",
        "send_email_digest",
        "flush_notification_digest",
    }
)


def check_tool_ask_before(
    policy: AskBeforePolicy | None,
    approver: ActionApprover | None,
    tool_name: str,
    tool_input: Mapping[str, object],
) -> str | None:
    """Ask before a tool call that deletes files or sends data out.

    Args:
        policy: The user's switches, or None to ask about nothing.
        approver: Asks the user, or None to ask about nothing.
        tool_name: The tool.
        tool_input: The input of the call.

    Returns:
        A ``"Permission Denied: ..."`` text if the call must not run, or None if it may.
    """
    if policy is None or approver is None:
        return None
    concern = _concern(policy, tool_name, tool_input)
    if concern is None:
        return None
    deletes = _concern(replace(policy, network_egress=False), tool_name, tool_input) is not None
    action = _DELETE_ACTION if deletes else _EGRESS_ACTION
    approved, reason = approver.require(action, describe_call(tool_name, tool_input), concern)
    return None if approved else f"Permission Denied: {reason}"


def _concern(
    policy: AskBeforePolicy, tool_name: str, tool_input: Mapping[str, object]
) -> str | None:
    if tool_name in _COMMAND_INPUTS:
        command = str(tool_input.get(_COMMAND_INPUTS[tool_name]) or "")
        return policy.command_concern(command, Path())
    if tool_name in _DELETING_TOOLS and policy.delete_files:
        return policy.action_concern(tool_name)
    return policy.action_concern(tool_name) if tool_name in _SENDING_TOOLS else None


def confirm_spend_over_threshold(
    policy: AskBeforePolicy | None,
    approver: ActionApprover | None,
    *,
    turn_budget_reason: str,
    is_cost_limit: bool,
) -> tuple[bool, str]:
    """Decide whether a turn may go on after it reached its own cost cap.

    The caps for a conversation and for a day hold in any case.

    Returns:
        Whether the turn may go on, and the reason.
    """
    if policy is None or not is_cost_limit:
        return (False, turn_budget_reason)
    if not policy.spend_over_threshold:
        return (True, "spend_over_threshold disabled")
    if approver is None or isinstance(approver, PolicyApprover):
        return (False, turn_budget_reason)
    approved, reason = approver.require(
        SPEND_ACTION,
        "Continue task after exceeding per-turn cost cap",
        turn_budget_reason,
    )
    if approved:
        return (True, reason)
    return (False, f"{turn_budget_reason} ({reason})")
