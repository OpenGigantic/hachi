"""BB-1405: which denials a person can approve, and which none can."""

from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

import pytest

from hachi.core.security import (
    InteractivePermissionGate,
    PermissionDecision,
    PermissionGate,
    PermissionRequest,
    generate_permissions_og,
)


class _Person:
    """Answers every request the same way, and remembers what was asked."""

    def __init__(self, action: str = "approve") -> None:
        self.asked: list[PermissionRequest] = []
        self._action = action

    def __call__(self, request: PermissionRequest) -> PermissionDecision:
        self.asked.append(request)
        return PermissionDecision(action=self._action)  # type: ignore[arg-type]  # a test literal


def _base_gate(tmp_path: Path, tier: str = "guided", **settings: str) -> PermissionGate:
    """Build a gate that allows ``allowed``, blocks ``blocked``, and applies *settings*."""
    for name in ("allowed", "outside", "blocked"):
        (tmp_path / name).mkdir(exist_ok=True)
    rules = generate_permissions_og(tier, custom_paths=[str(tmp_path / "allowed")])
    for key, value in {"blocked_paths": str(tmp_path / "blocked"), **settings}.items():
        rules = re.sub(rf"(?m)^{key}=.*$", f"{key}={value}", rules)
    permissions_file = tmp_path / "device-permissions.og"
    permissions_file.write_text(rules, encoding="utf-8")
    return PermissionGate(permissions_file)


@pytest.mark.parametrize("operation", ["read", "write", "delete", "list"])
def test_a_blocked_folder_is_refused_without_asking(tmp_path: Path, operation: str) -> None:
    person = _Person()
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)

    result = gate.check_path(str(tmp_path / "blocked" / "id_rsa"), operation)

    assert not result.allowed
    assert "cannot be overridden" in result.reason
    assert person.asked == []


@pytest.mark.parametrize(
    "command",
    [
        "cat {blocked}/id_rsa",
        "code --file={blocked}/id_rsa",
        "rm -rf {blocked}",
        "rm -rf {blocked}/..",
        "bash -c 'rm -rf {blocked}/x'",
    ],
)
def test_a_command_on_a_blocked_folder_is_refused_without_asking(
    tmp_path: Path, command: str
) -> None:
    person = _Person()
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)

    result = gate.check_command(command.format(blocked=tmp_path / "blocked"))

    assert not result.allowed
    assert person.asked == []


@pytest.mark.parametrize(
    "command",
    [
        "grep key {blocked}/id_rsa",
        "scp -i{blocked}/id_rsa a b",
        "tar --file={blocked}/x.tar -c a",
        "tar czf out.tgz {parent}",
        "python3 -c \"print(open('{blocked}/id_rsa').read())\"",
        "bash -c 'cat {blocked}/id_rsa'",
        "bash -c 'cat {parent}/bl*/id_rsa'",
        "bash -c 'cat {parent}/[a-c]*/id_rsa'",
        "bash -c 'tar czf out.tgz {parent}/*'",
        "rsync -a {parent}/allowed/../blocked host:",
        "docker run -v {parent}:/data image",
        "{blocked}/tool",
    ],
)
def test_an_unlisted_command_that_reaches_a_blocked_folder_is_refused_without_asking(
    tmp_path: Path, command: str
) -> None:
    person = _Person()
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)

    result = gate.check_command(command.format(blocked=tmp_path / "blocked", parent=tmp_path))

    assert not result.allowed
    assert str(tmp_path / "blocked") in result.reason
    assert person.asked == []


@pytest.mark.parametrize(
    "command",
    ["rm -rf x", "shutdown now", "bash -c 'rm -rf x'", "/bin/rm -rf x", "bash -c 'echo;shutdown'"],
)
def test_a_blocked_command_pattern_asks_and_names_the_pattern(tmp_path: Path, command: str) -> None:
    person = _Person("deny")
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)

    result = gate.check_command(command)

    assert not result.allowed
    [request] = person.asked
    assert "is a blocked command pattern" in request.reason


@pytest.mark.parametrize(
    "command", ["mv x/.ssh {home}", "cp -R x/. {home}", "tar -xf x.tar -C {home}"]
)
def test_a_missing_blocked_folder_cannot_be_created_from_its_parent(
    tmp_path: Path, command: str
) -> None:
    person = _Person()
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)
    (tmp_path / "blocked").rmdir()

    result = gate.check_command(command.format(home=tmp_path))

    assert not result.allowed
    assert "cannot be overridden" in result.reason
    assert person.asked == []


def test_another_capitalization_of_a_blocked_folder_is_refused_without_asking(
    tmp_path: Path,
) -> None:
    person = _Person()
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)
    shouted = tmp_path / "BLOCKED"
    if not shouted.exists():
        pytest.skip("this file system tells BLOCKED from blocked")

    assert not gate.check_path(str(shouted / "key"), "read").allowed
    assert not gate.check_command(f"grep x {shouted}/key").allowed
    assert person.asked == []


@pytest.mark.skipif(sys.platform != "darwin", reason="Only a Mac takes these names for the same.")
@pytest.mark.parametrize(
    "spelling",
    [unicodedata.normalize("NFD", "Verträge"), "VERTRÄGE", "Vert\u200cräge"],
    ids=["decomposed", "capitals", "ignored character"],
)
def test_a_missing_blocked_folder_cannot_be_created_under_another_spelling(
    tmp_path: Path, spelling: str
) -> None:
    person = _Person()
    blocked = tmp_path / "allowed" / "Verträge"
    gate = InteractivePermissionGate(
        _base_gate(tmp_path, blocked_paths=str(blocked)), approval_handler=person
    )

    assert not gate.check_path(str(tmp_path / "allowed" / spelling / "key"), "write").allowed
    assert person.asked == []


@pytest.mark.parametrize("name", [".git", ".GIT", ".g\u200cit", ".git\ufeff"])
def test_no_spelling_opens_the_data_of_a_repository(tmp_path: Path, name: str) -> None:
    """A disk in the older format of the Mac ignores some characters in names, as Git knows."""
    gate = _base_gate(tmp_path)

    result = gate.check_path(str(tmp_path / "allowed" / name / "hooks" / "pre-commit"), "write")

    assert not result.allowed
    assert "Git repository" in result.reason


def test_a_blocked_folder_written_from_the_home_folder_is_recognized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    person = _Person()
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)

    for spelling in ("~/blocked/key", "$HOME/blocked/key", "${HOME}/blocked/key", "~/bl*/key"):
        assert not gate.check_command(f"bash -c 'cat {spelling}'").allowed
        assert not gate.check_command(f"grep x {spelling}").allowed

    assert person.asked == []


@pytest.mark.parametrize(
    ("settings", "path", "operation"),
    [
        ({"allow_write": "false"}, "allowed/note", "write"),
        ({"allow_write": "false"}, "outside/note", "write"),
        ({"max_file_size_mb": "0"}, "allowed/large", "read"),
        ({"max_file_size_mb": "0"}, "outside/large", "read"),
        ({}, "//server/share", "read"),
    ],
)
def test_a_limit_the_user_set_is_refused_without_asking(
    tmp_path: Path, settings: dict[str, str], path: str, operation: str
) -> None:
    person = _Person()
    gate = InteractivePermissionGate(_base_gate(tmp_path, **settings), approval_handler=person)
    for folder in ("allowed", "outside"):
        (tmp_path / folder / "large").write_text("content", encoding="utf-8")
    target = path if path.startswith("//") else str(tmp_path / path)

    assert not gate.check_path(target, operation).allowed
    assert person.asked == []


def test_a_disabled_terminal_is_refused_without_asking(tmp_path: Path) -> None:
    person = _Person()
    gate = InteractivePermissionGate(_base_gate(tmp_path, enabled="false"), approval_handler=person)

    result = gate.check_command("ls")

    assert not result.allowed
    assert "Terminal access is disabled" in result.reason
    assert person.asked == []


@pytest.mark.parametrize(
    "command",
    [
        "touch note",
        "python3 build.py",
        "python3 -c 'print(1 / 2)'",
        "bash -c 'wc -l *.py'",
        "npx node x.js",
        "pip install x",
        "git config a b",
        "find . -exec wc {} +",
    ],
)
def test_an_ordinary_command_denial_asks(tmp_path: Path, command: str) -> None:
    person = _Person("allow_once")
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)

    assert gate.check_command(command).allowed
    assert [request.target for request in person.asked] == [command]


@pytest.mark.parametrize(
    ("path", "operation"),
    [("outside/note", "read"), ("outside/note", "write"), ("allowed/note", "delete")],
)
def test_an_ordinary_path_denial_asks(tmp_path: Path, path: str, operation: str) -> None:
    person = _Person("allow_once")
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)

    assert gate.check_path(str(tmp_path / path), operation).allowed
    assert [(request.operation, request.target) for request in person.asked] == [
        (operation, str((tmp_path / path).resolve()))
    ]


def test_an_approved_command_is_remembered_for_the_session(tmp_path: Path) -> None:
    person = _Person("approve")
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)

    assert gate.check_command("touch note").allowed
    assert gate.check_command("touch note").allowed
    assert len(person.asked) == 1


def test_a_person_can_deny_a_command_with_a_reason(tmp_path: Path) -> None:
    gate = InteractivePermissionGate(
        _base_gate(tmp_path),
        approval_handler=lambda _request: PermissionDecision(action="deny", rationale="not now"),
    )

    result = gate.check_command("touch note")

    assert not result.allowed
    assert result.reason == "not now"


def test_an_approved_path_stops_counting_once_it_links_to_a_blocked_folder(tmp_path: Path) -> None:
    person = _Person("approve")
    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=person)
    target = tmp_path / "outside" / "link"
    assert gate.check_path(str(target), "write").allowed

    target.symlink_to(tmp_path / "blocked" / "authorized_keys")

    assert not gate.check_path(str(target), "write").allowed
    assert len(person.asked) == 1


def test_a_path_that_changes_while_the_person_decides_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "outside" / "link"

    def approve_after_a_swap(_request: PermissionRequest) -> PermissionDecision:
        target.symlink_to(tmp_path / "blocked" / "authorized_keys")
        return PermissionDecision(action="approve")

    gate = InteractivePermissionGate(_base_gate(tmp_path), approval_handler=approve_after_a_swap)

    assert not gate.check_path(str(target), "write").allowed


def test_an_action_the_tier_allows_does_not_ask(tmp_path: Path) -> None:
    person = _Person("deny")
    gate = InteractivePermissionGate(_base_gate(tmp_path, "unrestricted"), approval_handler=person)

    assert gate.require_action("send_email", "Send the report").allowed
    assert person.asked == []
