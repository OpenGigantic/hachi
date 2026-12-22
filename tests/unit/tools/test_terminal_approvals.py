"""BB-346: what a person sees and approves when a terminal tool needs permission."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import (
    InteractivePermissionGate,
    PermissionDecision,
    PermissionGate,
    PermissionRequest,
    generate_permissions_og,
)
from hachi.tools.os_tools import register_os_tools

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the commands under test are POSIX")


class _Terminal:
    """The terminal tools behind a guided gate, with a person who approves everything."""

    def __init__(self, tmp_path: Path) -> None:
        self.allowed, self.outside, self.blocked = (
            tmp_path / name for name in ("allowed", "outside", "blocked")
        )
        for folder in (self.allowed, self.outside, self.blocked):
            folder.mkdir()
        rules = generate_permissions_og("guided", custom_paths=[str(self.allowed)])
        rules = re.sub(r"(?m)^blocked_paths=.*$", f"blocked_paths={self.blocked}", rules)
        permissions_file = tmp_path / "device-permissions.og"
        permissions_file.write_text(rules, encoding="utf-8")
        self.asked: list[PermissionRequest] = []
        self._registry = ToolRegistry()
        gate = InteractivePermissionGate(PermissionGate(permissions_file), self._approve)
        register_os_tools(self._registry, gate)

    def _approve(self, request: PermissionRequest) -> PermissionDecision:
        self.asked.append(request)
        return PermissionDecision(action="approve")

    def call(self, tool: str, **tool_input: str) -> str:
        return str(self._registry.execute(ToolCall(id="1", name=tool, input=tool_input)))


@pytest.fixture
def terminal(tmp_path: Path) -> _Terminal:
    return _Terminal(tmp_path)


def test_the_request_names_the_command_and_its_folder(terminal: _Terminal) -> None:
    terminal.call("run_terminal_command", command="touch note", cwd=str(terminal.allowed))

    [request] = terminal.asked
    assert request.target == "touch note"
    assert str(terminal.allowed) in request.reason
    assert (terminal.allowed / "note").exists()


def test_a_command_with_a_path_outside_the_allowed_folders_asks_once(terminal: _Terminal) -> None:
    (terminal.outside / "note").write_text("from outside", encoding="utf-8")
    command = f"cp {terminal.outside / 'note'} {terminal.outside / 'copy'}"

    terminal.call("run_terminal_command", command=command, cwd=str(terminal.allowed))

    [request] = terminal.asked
    assert request.target == command
    assert str(terminal.outside / "copy") in request.reason
    assert (terminal.outside / "copy").exists()


def test_an_approval_does_not_carry_over_to_a_blocked_folder(terminal: _Terminal) -> None:
    (terminal.blocked / "note").write_text("secret-value", encoding="utf-8")
    (terminal.allowed / "note").write_text("plain", encoding="utf-8")
    command = "grep -h . note"
    assert "plain" in terminal.call(
        "run_terminal_command", command=command, cwd=str(terminal.allowed)
    )

    refused = terminal.call("run_terminal_command", command=command, cwd=str(terminal.blocked))

    assert "Permission Denied" in refused
    assert "secret-value" not in refused
    assert len(terminal.asked) == 1


def test_an_approval_does_not_carry_over_to_another_folder(terminal: _Terminal) -> None:
    for folder in (terminal.allowed, terminal.outside):
        terminal.call("run_terminal_command", command="touch note", cwd=str(folder))

    assert len(terminal.asked) == 2


def test_listing_a_folder_that_contains_a_blocked_one_asks(
    terminal: _Terminal, tmp_path: Path
) -> None:
    assert "outside" in terminal.call("run_terminal_command", command=f"ls {tmp_path}")
    assert len(terminal.asked) == 1

    assert "Permission Denied" in terminal.call(
        "run_terminal_command", command=f"find {tmp_path} -delete"
    )
    assert "Permission Denied" in terminal.call("run_terminal_command", command=f"ls -R {tmp_path}")
    assert len(terminal.asked) == 1


def test_a_shell_script_is_shown_and_approved_as_a_whole(terminal: _Terminal) -> None:
    script = "echo one > first\necho two > second"

    terminal.call("run_shell_script", script=script, cwd=str(terminal.allowed))
    assert (terminal.allowed / "second").read_text(encoding="utf-8") == "two\n"
    terminal.call("run_shell_script", script="echo other", cwd=str(terminal.allowed))

    first, second = terminal.asked
    assert script in first.target
    assert "echo other" in second.target


def test_a_shell_script_that_names_a_blocked_folder_is_refused(terminal: _Terminal) -> None:
    refused = terminal.call("run_shell_script", script=f"echo hi; cat {terminal.blocked}/key")

    assert "Permission Denied" in refused
    assert terminal.asked == []
