"""Decide whether a terminal tool may run, with one approval request for the whole command."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from hachi.core.security import (
    AskBeforePolicy,
    InteractivePermissionGate,
    PermissionResult,
    SwitchGate,
)
from hachi.tools._file_tool_hints import suggest_file_tool
from hachi.tools._terminal_path_guard import (
    check_shell_script,
    check_terminal_paths,
    names_another_repository,
)
from hachi.tools._terminal_workspace_guard import (
    WorkspaceGate,
    check_workspace,
    command_environment,
)

_CHANGED = "Permission Denied: a path changed while the request was waiting."
_STILL_WORKS = (
    "Nobody can approve it now. The file tools, and commands such as ls, cat, head, and find, "
    "work without approval."
)


class TerminalGate(WorkspaceGate, Protocol):
    """What the terminal tools need from a permission gate."""

    @property
    def ask_before(self) -> AskBeforePolicy:
        """The user's switches for what needs approval in every tier."""
        ...

    def check_command(self, command: str, cwd: str | None = None) -> PermissionResult:
        """Check whether *command* may run in *cwd*."""
        ...


class _PathReview:
    """Checks a command's paths without asking, and keeps them with the reasons to ask."""

    def __init__(self, gate: InteractivePermissionGate) -> None:
        self._gate = gate
        self.concerns: list[str] = []
        self.checked: list[tuple[str, str]] = []

    @property
    def tier(self) -> str:
        """The active permission tier."""
        return self._gate.tier

    @property
    def blocked_folders(self) -> tuple[Path, ...]:
        """The folders that no approval opens."""
        return self._gate.blocked_folders

    @property
    def blocked_commands(self) -> tuple[str, ...]:
        """The command patterns that no approval allows."""
        return self._gate.blocked_commands

    def check_path(self, path: str, operation: str) -> PermissionResult:
        """Return a denial only if no approval can lift it."""
        self.checked.append((path, operation))
        result = self._gate.preview_path(path, operation)
        if result.allowed or result.final:
            return result
        self.concerns.append(result.reason)
        if operation == "delete" and path not in result.reason:
            # The command can name another place, through a link.
            self.concerns.append(f"This takes '{path}' out of its folder.")
        return PermissionResult(True, result.reason)


def _denial(result: PermissionResult) -> str | None:
    return None if result.allowed else f"Permission Denied: {result.reason}"


def _command_denial(gate: TerminalGate, result: PermissionResult, command: str) -> str | None:
    """Return the denial of *command*, with what works instead if nobody could be asked.

    Without that, a model takes the denial for the end of the task (BB-512).
    """
    denied = _denial(result)
    was_asked = isinstance(gate, InteractivePermissionGate) and gate.can_ask()
    if denied is None or result.final or was_asked or gate.tier != "guided":
        return denied
    return f"{denied} {_STILL_WORKS} {suggest_file_tool(command, can_ask=False)}".rstrip()


def _switch_result(gate: TerminalGate, command: str, cwd: str) -> PermissionResult:
    """Return whether the user's switches let *command* run without approval."""
    concern = gate.ask_before.command_concern(command, Path(cwd or ".").expanduser())
    return PermissionResult(concern is None, concern or "")


def _denial_by_rules(gate: TerminalGate, command: str, cwd: str) -> str | None:
    """Return why the rules refuse *command*, without asking anyone."""
    denied = _command_denial(gate, gate.check_command(command, cwd), command)
    denied = denied or check_terminal_paths(gate, command, cwd)
    return denied or _denial(check_workspace(gate, command, cwd))


def _ask_about(switch: PermissionResult, gate: TerminalGate, text: str, cwd: str) -> str | None:
    """Ask about what a switch covers in *text*, and return a denial unless it is approved."""
    if switch.allowed or not isinstance(gate, SwitchGate):
        return _denial(switch)
    places = _places(gate, text, cwd)
    denied = _denial(gate.check_command(text, cwd, [switch.reason]))
    return denied or (_CHANGED if _places(gate, text, cwd) != places else None)


def _places(gate: InteractivePermissionGate, command: str, cwd: str) -> list[tuple[str, str]]:
    """Return the real paths that *command* uses now, and what it does with each."""
    review = _PathReview(gate)
    check_terminal_paths(review, command, cwd)
    return review.checked


def _changed_since(
    before: PermissionResult, gate: TerminalGate, command: str, cwd: str
) -> str | None:
    """Return a denial if a script that *command* runs isn't what the person approved."""
    if _switch_result(gate, command, cwd) == before:
        return None
    return "Permission Denied: a script changed while the request was waiting."


@dataclass(frozen=True, slots=True)
class TerminalVerdict:
    """Whether a command may run, and how.

    Attributes:
        denial: Why the command must not run, or None if it may.
        environment: The environment it must run with, or None for the one every command gets.
    """

    denial: str | None = None
    environment: dict[str, str] | None = None


def review_terminal_command(gate: TerminalGate, command: str, cwd: str) -> TerminalVerdict:
    """Decide whether *command* may run in *cwd*.

    A gate that can ask a person gets one request that names the command, its folder, every
    path outside the allowed folders, what is unsafe in the repository or the project, and
    what one of the user's switches covers.
    A person who approves an unsafe folder gets the command as written, with its hooks.

    Args:
        gate: The session's permission gate.
        command: The command line.
        cwd: The folder the command runs in.
    """
    if gate.tier != "unrestricted" and names_another_repository(command):
        return TerminalVerdict(
            "Permission Denied: Git can use only the repository of its working folder here. "
            "Leave out -C, --git-dir, and --work-tree, and give that folder as cwd."
        )
    switch = _switch_result(gate, command, cwd)
    if not isinstance(gate, InteractivePermissionGate) or isinstance(gate, SwitchGate):
        denied = _denial_by_rules(gate, command, cwd)
        if denied is None and not switch.allowed:
            denied = _ask_about(switch, gate, command, cwd) or _denial_by_rules(gate, command, cwd)
        denied = denied or _changed_since(switch, gate, command, cwd)
        return TerminalVerdict(denied, None if denied else command_environment(gate, command))
    review = _PathReview(gate)
    denied = check_terminal_paths(review, command, cwd)
    if denied is not None:
        return TerminalVerdict(denied)
    places = list(review.checked)
    workspace = check_workspace(review, command, cwd, for_approval=True)
    if workspace.final:
        return TerminalVerdict(_denial(workspace))
    reasons = [*review.concerns, *(item.reason for item in (workspace, switch) if not item.allowed)]
    asked = gate.check_command(command, cwd, list(dict.fromkeys(reasons)))
    denied = _command_denial(gate, asked, command)
    if denied is not None:
        return TerminalVerdict(denied)
    # Check again: during the wait, a path may have become a link to a blocked folder, or the
    # repository or a script may have gained a problem that the person didn't see.
    second = _PathReview(gate)
    denied = check_terminal_paths(second, command, cwd)
    if denied is None and second.checked != places:
        denied = _CHANGED
    current = check_workspace(_PathReview(gate), command, cwd, for_approval=True)
    if denied is None and (current.final or current.reason != workspace.reason):
        denied = _denial(current)
    denied = denied or _changed_since(switch, gate, command, cwd)
    is_as_written = denied is not None or not current.allowed
    return TerminalVerdict(denied, None if is_as_written else command_environment(gate, command))


def shell_script_denial(gate: TerminalGate, shell: str, script: str, cwd: str) -> str | None:
    """Return why *script* must not run in *shell*, or None if it may run.

    Args:
        gate: The session's permission gate.
        shell: The interpreter that runs the script.
        script: The script, which the approval request shows in full.
        cwd: The folder the script runs in.
    """
    switch = _switch_result(gate, script, cwd)
    text = f"{shell}\n{script}"
    if isinstance(gate, InteractivePermissionGate) and not isinstance(gate, SwitchGate):
        review = _PathReview(gate)
        denied = check_shell_script(review, script, cwd)
        if denied is not None:
            return denied
        concerns = [*review.concerns, *([] if switch.allowed else [switch.reason])]
        denied = _command_denial(gate, gate.check_command(text, cwd, concerns), script)
        second = _PathReview(gate)  # The folder may have become a link during the wait.
        denied = denied or check_shell_script(second, script, cwd)
        denied = denied or (None if second.checked == review.checked else _CHANGED)
    else:
        denied = _command_denial(gate, gate.check_command(shell), script)
        denied = denied or check_shell_script(gate, script, cwd)
        denied = denied or _ask_about(switch, gate, text, cwd)
    return denied or _changed_since(switch, gate, script, cwd)
