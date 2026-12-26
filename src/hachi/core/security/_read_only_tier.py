"""What the sandbox tier allows: reading, and nothing that changes something.

The tier decides, not the permissions file, because every sandbox file that Hachi generated
before BB-1358 says ``allow_write=true``. Tools are listed by what they read, so a tool that
nobody has listed, such as one from an MCP server, is refused.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.security._ask_before import NO_SWITCHES, AskBeforePolicy, describe_call
from hachi.core.security._command_policy import refuse_command, split_command

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from hachi.core.security._approvals import ActionApprover

_READ_ONLY_TIER = "sandbox"
_READING_OPERATIONS = frozenset({"read", "list"})


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_READING_TOOLS = _words(
    # Files. The permission gate allows only commands that read, if the user enabled any.
    "read_file find_files query_file list_attachments read_attachment run_terminal_command "
    # The web.
    "web_search extract_url "
    # Skills, roles, setup, and schedules.
    "search_skills list_skills peek_skill load_skill skill_dependencies check_skill_assertions "
    "skill_changelog skill_traverse_hints use_tools list_roles list_schedules get_agent_config "
    "list_mcp_servers "
    # The turn itself. A sub-agent gets the same limit.
    "core_suspend_workflow delegate_task delegate_parallel_tasks notify_user "
    # Hachi's own memory, which every tier keeps.
    "core_search_memory core_search_sessions core_search_user_profile core_save_memory "
    "core_save_user_profile core_save_user_profile_structured core_delete_memory "
    "core_delete_user_profile "
    # Integrations.
    "google_find_free_time google_get_events_for_date google_list_contacts google_list_emails "
    "google_list_events google_list_gmail_labels google_list_task_lists google_list_tasks "
    "google_plan_my_day google_read_doc google_read_email_thread google_read_sheet "
    "google_search_contact google_search_drive google_search_emails google_not_configured "
    "slack_list_channels slack_read_channel slack_read_thread slack_search_messages "
    "notion_query_database notion_read_page notion_search_workspace "
    "github_get_issue github_get_pull_request github_get_repository github_list_branches "
    "github_list_commits github_list_directory github_list_issue_comments github_list_issues "
    "github_list_pull_request_comments github_list_pull_request_files github_list_pull_requests "
    "github_list_repositories github_read_file github_search_code "
    "gitlab_get_merge_request gitlab_get_project gitlab_list_branches gitlab_list_merge_requests "
    "gitlab_list_projects gitlab_read_file "
    "setup_google_capability setup_slack_capability setup_notion_capability "
    "setup_github_capability setup_gitlab_capability"
)

_READING_COMMANDS = _words("cat type head tail ls dir find tree pwd cd echo which where whoami")
_READING_GIT_COMMANDS = _words(
    "blame cat-file check-ignore describe diff for-each-ref grep log ls-files ls-tree merge-base "
    "rev-list rev-parse shortlog show show-ref status version"
)


def is_read_only(tier: str) -> bool:
    """Return whether *tier* lets the agent read but not change anything."""
    return tier == _READ_ONLY_TIER


def _refusal(what: str) -> str:
    return (
        f"{what} in the '{_READ_ONLY_TIER}' tier, which is read-only. No approval can change that. "
        "The user can choose another tier in Hachi's settings or with `hachi permissions`."
    )


def refuse_operation(tier: str, operation: str) -> str | None:
    """Return why *tier* refuses a filesystem *operation* on every path, or None."""
    if not is_read_only(tier) or operation in _READING_OPERATIONS:
        return None
    return _refusal(f"{operation.capitalize()} operations are disabled")


def refuse_changes(tier: str, command: str) -> str | None:
    """Return why *tier* refuses a terminal *command* that may change something, or None."""
    if not is_read_only(tier):
        return None
    stem, args = split_command(command)
    if stem == "git":
        reads = next((arg for arg in args if arg != "--no-pager"), "") in _READING_GIT_COMMANDS
    else:
        reads = stem in _READING_COMMANDS
    if reads and refuse_command(command) is None:
        return None
    return _refusal(f"'{command.strip()}' isn't known to only read, so it is blocked")


class ToolAccess:
    """Which of a session's tools may run in its permission tier, and which ask first."""

    def __init__(
        self,
        tier: str,
        ask_before: AskBeforePolicy | None = None,
        approver: ActionApprover | None = None,
    ) -> None:
        """Create the access rules for a session.

        Args:
            tier: The session's permission tier.
            ask_before: The user's switches for what needs approval in every tier.
            approver: Asks the user. Without one, a call that needs approval is refused.
        """
        self._read_only = is_read_only(tier)
        self._ask_before = ask_before or NO_SWITCHES
        self._approver = approver
        self._declared: dict[Callable[..., object], bool] = {}
        self._sends: dict[Callable[..., object], Callable[[Mapping[str, object]], bool]] = {}

    def declare(
        self,
        handler: Callable[..., object],
        *,
        reads_only: bool,
        sends: Callable[[Mapping[str, object]], bool] | None = None,
    ) -> None:
        """Record what a generated tool does, whatever its name suggests.

        Args:
            handler: The tool.
            reads_only: Whether the sandbox tier may run it.
            sends: Tells from a call's input whether it sends data out or changes something
                elsewhere. By default, every call of a tool that isn't *reads_only* does.
        """
        self._declared[handler] = reads_only
        self._sends[handler] = sends or (lambda _input: not reads_only)

    def asks_before(
        self, tool_name: str, handler: Callable[..., object], tool_input: Mapping[str, object]
    ) -> bool:
        """Return whether :meth:`refusal` asks the user about this call of a tool."""
        return (
            not self._read_only and self._open_concern(tool_name, handler, tool_input) is not None
        )

    def tier_refusal(self, tool_name: str, handler: Callable[..., object]) -> str | None:
        """Return why the tier refuses every call of the tool, or None. This asks nobody."""
        if not self._read_only or self._only_reads(tool_name, handler):
            return None
        blocked = _refusal(f"'{tool_name}' is blocked")
        return f"Permission Denied: {blocked}"

    def refusal(
        self,
        tool_name: str,
        handler: Callable[..., object],
        tool_input: Mapping[str, object] | None = None,
    ) -> str | None:
        """Return why the tool may not run, or None if it may.

        This asks the user, and waits for the answer, if one of the switches covers the call.
        """
        if self._read_only:
            return self.tier_refusal(tool_name, handler)
        concern = self._open_concern(tool_name, handler, tool_input or {})
        if concern is None:
            return None
        return self._ask(tool_name, describe_call(tool_name, tool_input or {}), concern)

    def undo_refusal(self, summary: str, *, removes_file: bool) -> str | None:
        """Return why a change of a file may not be taken back, or None if it may.

        This asks the user, and waits for the answer, if a switch covers it.

        Args:
            summary: The file, and what happens to it.
            removes_file: Whether that deletes the file, instead of restoring what was in it.
        """
        concern = self._ask_before.undo_concern(removes_file=removes_file)
        return None if concern is None else self._ask("rollback_changes", summary, concern)

    def _ask(self, tool_name: str, summary: str, concern: str) -> str | None:
        if self._approver is None:
            return f"Permission Denied: {concern}"
        approved, reason = self._approver.require(tool_name, summary, concern)
        return None if approved else f"Permission Denied: {reason}"

    def _only_reads(self, tool: str, handler: Callable[..., object]) -> bool:
        return self._declared.get(handler, tool in _READING_TOOLS)

    def _open_concern(
        self, tool: str, handler: Callable[..., object], tool_input: Mapping[str, object]
    ) -> str | None:
        if self._only_reads(tool, handler):
            return None
        sends = self._sends.get(handler)
        if sends is None:
            return self._ask_before.tool_concern(tool, tool_input)
        return self._ask_before.action_concern(tool) if sends(tool_input) else None
