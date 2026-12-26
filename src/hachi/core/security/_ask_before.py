"""Ask before an action that one of the user's "Ask before…" switches covers.

The switches add to what the permission tier asks about, in every tier. Turning one off
never allows something that the tier asks about or refuses.

A tool that nobody has listed here counts as sending, so a new integration asks. What
Hachi sends to the model, search, speech, and memory services that the user set up isn't
covered, and neither is opening a web page.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.config import get_hachi_paths
from hachi.core.security._command_effects import deletion_in, sending_in
from hachi.core.security._shown_path import shown_path

if TYPE_CHECKING:
    from collections.abc import Mapping

# Each switch as the settings page names it, and its key in the settings file.
_SENDING = ("Before sending anything outside your machine", "network_egress")
_DELETING = ("Before deleting files", "delete_files")
_MAX_SHOWN_CHARACTERS = 2_000

# Says why an action is refused in a turn without a person to ask, as in a chat app.
NEEDS_A_PERSON = (
    "This action needs human approval, and nobody can be asked here. "
    "Ask for it in the terminal UI or the web chat, where you can approve it"
)


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Tools that change something here, besides those that only read. The permission gate
# reviews the terminal tools, because it knows the folder that a command runs in.
_LOCAL_TOOLS = _words(
    "write_file edit_file run_terminal_command run_shell_script "
    "generate_presentation write_word_document write_excel_workbook "
    "attach_file view_image save_skill set_agent_config add_mcp_server remove_mcp_server "
    "delete_schedule cancel_schedule buffer_notification browse_web browser_screenshot "
    "get_audio_info play_audio speak_text transcribe_audio transcribe_and_summarize"
)
# Tools that ask through the session's approver themselves, with a better description.
_TOOLS_THAT_ASK = _words(
    "rollback_changes google_send_email google_reply_thread google_share_file google_trash_file "
    "google_delete_event google_delete_task google_delete_contact "
    "github_create_issue github_update_issue github_comment_on_issue "
    "github_create_pull_request github_merge_pull_request github_comment_on_pull_request "
    "github_create_branch github_create_or_update_file"
)
_DELETES_BY_NAME = re.compile(
    r"delete|remove|trash|unlink|purge|erase|wipe|(^|[_-])rm(dir)?([_-]|$)", re.IGNORECASE
)
_DELETES_NO_FILE = _words(
    "delete_event delete_task delete_contact delete_schedule remove_mcp_server"
)


@dataclass(frozen=True, slots=True)
class AskBeforePolicy:
    """The ``[permissions.ask_before]`` switches of a session.

    Attributes:
        spend_over_threshold: Ask before a turn goes on over its cost cap.
        network_egress: Ask before something leaves this machine.
        delete_files: Ask before a file is deleted.
    """

    spend_over_threshold: bool = True
    network_egress: bool = True
    delete_files: bool = True

    @property
    def covers_actions(self) -> bool:
        """Whether a switch asks about what tools do."""
        return self.network_egress or self.delete_files

    def only_spending(self) -> AskBeforePolicy:
        """Return these switches without the two that ask about what tools do."""
        return AskBeforePolicy(self.spend_over_threshold, network_egress=False, delete_files=False)

    def command_concern(self, command: str, cwd: Path, *, is_shell: bool = True) -> str | None:
        """Return why *command* needs approval, or None if no switch covers it.

        Args:
            command: A command line, or a shell script.
            cwd: The folder it runs in.
            is_shell: Whether a shell reads *command*, or it is a program in another language.
        """
        concerns = []
        if self.delete_files and (sign := deletion_in(command, cwd, is_shell=is_shell)) is not None:
            concerns.append(f"It deletes files (`{sign}`), {_because(_DELETING)}.")
        if (
            self.network_egress
            and (sign := sending_in(command, cwd, is_shell=is_shell)) is not None
        ):
            concerns.append(f"It sends data out (`{sign}`), {_because(_SENDING)}.")
        return " ".join(concerns) or None

    def action_concern(self, action: str) -> str | None:
        """Return why *action*, which a tool asks for, needs approval in every tier, or None."""
        if self.delete_files and _deletes_files(action):
            is_undo = action == "rollback_changes"
            effect = "It deletes files" + (" or puts back older versions" if is_undo else "")
            return f"{effect}, {_because(_DELETING)}."
        return f"It sends data out, {_because(_SENDING)}." if self.network_egress else None

    def undo_concern(self, *, removes_file: bool) -> str | None:
        """Return why taking back a change of a file needs approval, or None if it doesn't.

        Args:
            removes_file: Whether that deletes the file, instead of restoring what was in it.
        """
        if not self.delete_files:
            return None
        effect = "It deletes files" if removes_file else "It replaces the file as it is now"
        return f"{effect}, {_because(_DELETING)}."

    def tool_concern(self, tool: str, tool_input: Mapping[str, object]) -> str | None:
        """Return why a call to *tool* needs approval, or None if it doesn't or asks itself."""
        if tool in _TOOLS_THAT_ASK:
            return None
        if tool == "python_sandbox":
            code = str(tool_input.get("script_content", ""))
            return self.command_concern(code, Path(), is_shell=False)
        is_local = tool in _LOCAL_TOOLS or (
            tool == "create_schedule"
            and tool_input.get("deliver_to") != "webhook"
            and not tool_input.get("webhook_url")
        )
        return None if is_local else self.action_concern(tool)


NO_SWITCHES = AskBeforePolicy(spend_over_threshold=False, network_egress=False, delete_files=False)


def _because(switch: tuple[str, str]) -> str:
    """Say which switch asks for approval, and where a person finds it."""
    label, key = switch
    file = shown_path(get_hachi_paths().global_config_toml)
    return (
        f'so it needs approval while "{label}" is on '
        f"(`{key}` under `[permissions.ask_before]` in {file})"
    )


def _deletes_files(action: str) -> bool:
    if action in {"rollback_changes", "python_sandbox"}:
        return True
    return action not in _DELETES_NO_FILE and _DELETES_BY_NAME.search(action) is not None


def describe_call(tool: str, tool_input: Mapping[str, object]) -> str:
    """Return a tool call as one line, for the person who decides on it."""
    shown = json.dumps(tool_input, ensure_ascii=False, default=str)
    if len(shown) > _MAX_SHOWN_CHARACTERS:
        hidden = len(shown) - _MAX_SHOWN_CHARACTERS
        shown = f"{shown[:_MAX_SHOWN_CHARACTERS]}… and {hidden} more characters"
    return f"{tool} {shown}"
