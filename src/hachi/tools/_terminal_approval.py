"""Decide whether a terminal tool may run, with one approval request for the whole command."""

from __future__ import annotations

from typing import Protocol

from hachi.core.security import InteractivePermissionGate, PermissionResult
from hachi.tools._terminal_path_guard import PathGate, check_terminal_paths


class TerminalGate(PathGate, Protocol):
    """What the terminal tools need from a permission gate."""

    def check_command(self, command: str) -> PermissionResult:
        """Check whether *command* may run."""
        ...


class _PathReview:
    """Checks a command's paths without asking, and keeps the reasons to ask."""

    def __init__(self, gate: InteractivePermissionGate) -> None:
        self._gate = gate
        self.concerns: list[str] = []

    def check_path(self, path: str, operation: str) -> PermissionResult:
        """Return a denial only if no approval can lift it."""
        result = self._gate.preview_path(path, operation)
        if result.allowed or result.final:
            return result
        self.concerns.append(result.reason)
        return PermissionResult(True, result.reason)


def _denial(result: PermissionResult) -> str | None:
    return None if result.allowed else f"Permission Denied: {result.reason}"


def terminal_command_denial(gate: TerminalGate, command: str, cwd: str) -> str | None:
    """Return why *command* must not run in *cwd*, or None if it may run.

    A gate that can ask a person gets one request that names the command, its folder, and
    every path outside the allowed folders.

    Args:
        gate: The session's permission gate.
        command: The command line.
        cwd: The folder the command runs in.
    """
    if not isinstance(gate, InteractivePermissionGate):
        return _denial(gate.check_command(command)) or check_terminal_paths(gate, command, cwd)
    review = _PathReview(gate)
    denied = check_terminal_paths(review, command, cwd)
    if denied is None:
        denied = _denial(gate.check_command(command, cwd, review.concerns))
    # Check again: a path may have become a link to a blocked folder during the wait.
    return denied or check_terminal_paths(_PathReview(gate), command, cwd)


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
