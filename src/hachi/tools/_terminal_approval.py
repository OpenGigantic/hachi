"""Decide whether a terminal tool may run, with one approval request for the whole command."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from hachi.core.security import InteractivePermissionGate, PermissionResult
from hachi.tools._terminal_path_guard import check_terminal_paths
from hachi.tools._terminal_workspace_guard import (
    WorkspaceGate,
    check_workspace,
    command_environment,
)


class TerminalGate(WorkspaceGate, Protocol):
    """What the terminal tools need from a permission gate."""

    def check_command(self, command: str) -> PermissionResult:
        """Check whether *command* may run."""
        ...


class _PathReview:
    """Checks a command's paths without asking, and keeps the reasons to ask."""

    def __init__(self, gate: InteractivePermissionGate) -> None:
        self._gate = gate
        self.concerns: list[str] = []

    @property
    def tier(self) -> str:
        """The active permission tier."""
        return self._gate.tier

    def check_path(self, path: str, operation: str) -> PermissionResult:
        """Return a denial only if no approval can lift it."""
        result = self._gate.preview_path(path, operation)
        if result.allowed or result.final:
            return result
        self.concerns.append(result.reason)
        return PermissionResult(True, result.reason)


def _denial(result: PermissionResult) -> str | None:
    return None if result.allowed else f"Permission Denied: {result.reason}"


@dataclass(frozen=True, slots=True)
class TerminalVerdict:
    """Whether a command may run, and how.

    Attributes:
        denial: Why the command must not run, or None if it may.
        environment: The environment it must run with, or None to inherit Hachi's.
    """

    denial: str | None = None
    environment: dict[str, str] | None = None


def review_terminal_command(gate: TerminalGate, command: str, cwd: str) -> TerminalVerdict:
    """Decide whether *command* may run in *cwd*.

    A gate that can ask a person gets one request that names the command, its folder, every
    path outside the allowed folders, and what is unsafe in the repository or the project.
    A person who approves an unsafe folder gets the command as written, with its hooks.

    Args:
        gate: The session's permission gate.
        command: The command line.
        cwd: The folder the command runs in.
    """
    if not isinstance(gate, InteractivePermissionGate):
        denied = _denial(gate.check_command(command)) or check_terminal_paths(gate, command, cwd)
        denied = denied or _denial(check_workspace(gate, command, cwd))
        return TerminalVerdict(denied, None if denied else command_environment(gate, command))
    review = _PathReview(gate)
    denied = check_terminal_paths(review, command, cwd)
    if denied is not None:
        return TerminalVerdict(denied)
    workspace = check_workspace(review, command, cwd, for_approval=True)
    if workspace.final:
        return TerminalVerdict(_denial(workspace))
    reasons = [*review.concerns, *([] if workspace.allowed else [workspace.reason])]
    denied = _denial(gate.check_command(command, cwd, list(dict.fromkeys(reasons))))
    if denied is not None:
        return TerminalVerdict(denied)
    # Check again: during the wait, a path may have become a link to a blocked folder, or the
    # repository may have gained a problem that the person didn't see.
    denied = check_terminal_paths(_PathReview(gate), command, cwd)
    current = check_workspace(_PathReview(gate), command, cwd, for_approval=True)
    if denied is None and (current.final or current.reason != workspace.reason):
        denied = _denial(current)
    if denied is not None or not current.allowed:
        return TerminalVerdict(denied)
    return TerminalVerdict(None, command_environment(gate, command))


def shell_script_denial(gate: TerminalGate, shell: str, script: str, cwd: str) -> str | None:
    """Return why *script* must not run in *shell*, or None if it may run.

    Args:
        gate: The session's permission gate.
        shell: The interpreter that runs the script.
        script: The script, which the approval request shows in full.
        cwd: The folder the script runs in.
    """
    if not isinstance(gate, InteractivePermissionGate):
        return _denial(gate.check_command(shell))
    return _denial(gate.check_command(f"{shell}\n{script}", cwd))
