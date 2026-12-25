"""BB-1346: what a person sees and approves when a terminal tool needs permission."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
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
        self.while_waiting: Callable[[], None] = lambda: None
        self._registry = ToolRegistry()
        gate = InteractivePermissionGate(PermissionGate(permissions_file), self._approve)
        register_os_tools(self._registry, gate)

    def _approve(self, request: PermissionRequest) -> PermissionDecision:
        self.asked.append(request)
        self.while_waiting()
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


def test_a_command_that_never_runs_is_not_asked_about(terminal: _Terminal) -> None:
    """BB-483: a person approved `mv a b && mv c d`, and Hachi then refused it."""
    command = "touch note && touch other"

    result = terminal.call("run_terminal_command", command=command, cwd=str(terminal.allowed))

    assert "Shell operators are not allowed" in result
    assert terminal.asked == []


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


def _repository(folder: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(folder)], check=True, timeout=30)
    return folder


def test_an_unsafe_form_of_an_allowed_command_asks(terminal: _Terminal) -> None:
    (terminal.allowed / "old").touch()

    terminal.call(
        "run_terminal_command", command="find . -name old -delete", cwd=str(terminal.allowed)
    )

    [request] = terminal.asked
    assert request.target == "find . -name old -delete"
    assert not (terminal.allowed / "old").exists()


def test_a_repository_with_an_unsafe_setting_asks_once_and_names_it(terminal: _Terminal) -> None:
    repository = _repository(terminal.allowed)
    subprocess.run(
        ["git", "-C", str(repository), "config", "diff.external", "echo"], check=True, timeout=30
    )

    terminal.call("run_terminal_command", command="git status", cwd=str(repository))

    [request] = terminal.asked
    assert "diff.external" in request.reason


def test_a_safe_repository_does_not_ask(terminal: _Terminal) -> None:
    repository = _repository(terminal.allowed)

    output = terminal.call("run_terminal_command", command="git status", cwd=str(repository))

    assert "No commits yet" in output
    assert terminal.asked == []


def test_a_repository_inside_a_blocked_folder_is_refused(terminal: _Terminal) -> None:
    repository = _repository(terminal.blocked)
    (terminal.allowed / ".git").write_text(f"gitdir: {repository / '.git'}\n", encoding="utf-8")

    refused = terminal.call("run_terminal_command", command="git log", cwd=str(terminal.allowed))

    assert "Permission Denied" in refused
    assert terminal.asked == []


def test_a_refused_form_names_an_unsafe_repository_setting(terminal: _Terminal) -> None:
    repository = _repository(terminal.allowed)
    subprocess.run(
        ["git", "-C", str(repository), "config", "core.other", "echo"], check=True, timeout=30
    )

    terminal.call("run_terminal_command", command="git push origin main", cwd=str(repository))

    [request] = terminal.asked
    assert "core.other" in request.reason


def test_a_session_approval_does_not_cover_a_new_problem(terminal: _Terminal) -> None:
    repository = _repository(terminal.allowed)
    for setting in ("diff.external", "diff.external", "core.other"):
        subprocess.run(
            ["git", "-C", str(repository), "config", "--unset-all", "diff.external"],
            check=False,
            timeout=30,
        )
        subprocess.run(
            ["git", "-C", str(repository), "config", setting, "echo"], check=True, timeout=30
        )
        terminal.call("run_terminal_command", command="git status", cwd=str(repository))

    first, second = terminal.asked
    assert "diff.external" in first.reason
    assert "core.other" in second.reason


def test_a_repository_that_becomes_unsafe_during_the_wait_is_refused(terminal: _Terminal) -> None:
    repository = _repository(terminal.allowed)
    (repository / "note").touch()

    def add_setting() -> None:
        subprocess.run(
            ["git", "-C", str(repository), "config", "core.other", "echo"], check=True, timeout=30
        )

    terminal.while_waiting = add_setting

    refused = terminal.call(
        "run_terminal_command", command="git update-index --add note", cwd=str(repository)
    )

    assert "core.other" in refused
    assert len(terminal.asked) == 1
