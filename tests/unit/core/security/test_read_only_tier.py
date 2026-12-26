"""BB-1358: the sandbox tier is read-only, whatever the permissions file says about writing."""

from __future__ import annotations

import os
import subprocess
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

# What Hachi generated for the sandbox tier before BB-1358, and so what users have on disk.
_EXISTING_FILE = Path(__file__).parents[3] / "fixtures" / "permissions" / "existing-sandbox.og"


class _Person:
    """A person who approves every request, and remembers what was asked."""

    def __init__(self) -> None:
        self.asked: list[PermissionRequest] = []

    def __call__(self, request: PermissionRequest) -> PermissionDecision:
        self.asked.append(request)
        return PermissionDecision(action="approve")


class _Device:
    """Two folders, and a permissions file that a sandbox user already has."""

    def __init__(self, root: Path) -> None:
        self.allowed, self.blocked = root / "allowed", root / "blocked"
        for folder in (self.allowed, self.blocked):
            folder.mkdir()
        self.note = self.allowed / "note.txt"
        self.note.write_text("original", encoding="utf-8")
        self.permissions_file = root / "device-permissions.og"
        text = _EXISTING_FILE.read_text(encoding="utf-8")
        self.save(text.format(allowed=self.allowed, blocked=self.blocked))

    def save(self, text: str) -> None:
        self.permissions_file.write_text(text, encoding="utf-8")

    def edit(self, old: str, new: str) -> None:
        text = self.permissions_file.read_text(encoding="utf-8")
        assert old in text
        self.save(text.replace(old, new))

    def allow_terminal(self, commands: str = "*") -> None:
        self.edit("enabled=false\nallowed_commands=", f"enabled=true\nallowed_commands={commands}")

    def gate(self) -> PermissionGate:
        return PermissionGate(self.permissions_file)


@pytest.fixture
def device(tmp_path: Path) -> _Device:
    return _Device(tmp_path)


def _call(gate: PermissionGate | InteractivePermissionGate, tool: str, **tool_input: str) -> str:
    registry = ToolRegistry()
    register_os_tools(registry, gate)
    return str(registry.execute(ToolCall(id="1", name=tool, input=tool_input)))


def test_an_existing_sandbox_file_does_not_let_the_agent_write(device: _Device) -> None:
    result = _call(device.gate(), "write_file", path=str(device.note), content="changed")

    assert device.note.read_text(encoding="utf-8") == "original"
    assert "Permission Denied" in result
    assert "read-only" in result


@pytest.mark.parametrize("operation", ["write", "delete"])
def test_nobody_is_asked_to_approve_a_change(device: _Device, operation: str) -> None:
    person = _Person()
    gate = InteractivePermissionGate(device.gate(), approval_handler=person)

    result = gate.check_path(str(device.note), operation)

    assert not result.allowed
    assert result.final
    assert person.asked == []


def test_reading_still_works(device: _Device) -> None:
    assert "original" in _call(device.gate(), "read_file", path=str(device.note))
    assert device.gate().check_path(str(device.allowed), "list").allowed


def test_the_users_own_edits_stay_in_force_and_on_disk(device: _Device, tmp_path: Path) -> None:
    extra, private = tmp_path / "extra", device.allowed / "private"
    for folder in (extra, private):
        folder.mkdir()
    device.edit(f"allowed_paths={device.allowed}", f"allowed_paths={device.allowed}, {extra}")
    device.edit(f"blocked_paths={device.blocked}", f"blocked_paths={device.blocked}, {private}")
    device.edit("max_file_size_mb=50", "max_file_size_mb=7")
    before = device.permissions_file.read_bytes()

    gate = device.gate()

    assert gate.check_path(str(extra / "a"), "read").allowed
    assert not gate.check_path(str(extra / "a"), "write").allowed
    assert not gate.check_path(str(private / "a"), "read").allowed
    assert gate.max_file_size_bytes == 7 * 1024 * 1024
    assert device.permissions_file.read_bytes() == before


@pytest.mark.parametrize("text", [None, "not an .og file", "::node[device_access]\ntier=other"])
def test_a_missing_or_broken_file_is_read_only_too(device: _Device, text: str | None) -> None:
    device.permissions_file.unlink()
    if text is not None:
        device.save(text)
    desktop_file = str(Path.home() / "Desktop" / "note.txt")

    assert device.gate().tier == "sandbox"
    assert device.gate().check_path(desktop_file, "read").allowed
    assert not device.gate().check_path(desktop_file, "write").allowed


def test_a_new_sandbox_file_says_that_writing_is_off(device: _Device) -> None:
    assert "allow_write=false" in generate_permissions_og("sandbox")


@pytest.mark.parametrize("tier", ["guided", "unrestricted"])
def test_the_other_tiers_still_write(device: _Device, tier: str) -> None:
    device.save(generate_permissions_og(tier, custom_paths=[str(device.allowed)]))

    result = _call(device.gate(), "write_file", path=str(device.note), content="changed")

    assert "Successfully wrote" in result
    assert device.note.read_text(encoding="utf-8") == "changed"


_CHANGING_COMMANDS = [
    "mkdir new",
    "touch new",
    "rm note.txt",
    "rmdir empty",
    "cp note.txt new",
    "mv note.txt new",
    "git add note.txt",
    "git commit -m x --allow-empty",
    "git branch new",
    "git tag new",
    "git init new",
    "find . -name note.txt -delete",
    "tee new",
    "python3 -c \"open('new', 'w')\"",
]


@pytest.mark.skipif(os.name == "nt", reason="the commands under test are POSIX")
class TestTerminal:
    """A user can turn the terminal on in a sandbox file, and it then only reads."""

    @pytest.fixture
    def repository(self, device: _Device) -> Path:
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        (device.allowed / "empty").mkdir()
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "one"]):
            command = ["git", *identity, *args]
            subprocess.run(command, cwd=device.allowed, check=True, capture_output=True)
        return device.allowed

    @staticmethod
    def _contents(folder: Path) -> dict[str, str]:
        """Return every file outside ``.git``, and the refs and staged files."""
        files = {
            str(path.relative_to(folder)): path.read_text(encoding="utf-8")
            if path.is_file()
            else ""
            for path in folder.rglob("*")
            if ".git" not in path.parts
        }
        for query in (["for-each-ref"], ["ls-files", "--stage"]):
            shown = subprocess.run(["git", *query], cwd=folder, check=True, capture_output=True)
            files[" ".join(query)] = shown.stdout.decode()
        return files

    @pytest.mark.parametrize("command", _CHANGING_COMMANDS)
    @pytest.mark.parametrize("attended", [False, True])
    def test_a_command_that_changes_something_is_refused(
        self, device: _Device, repository: Path, command: str, attended: bool
    ) -> None:
        device.allow_terminal()
        person = _Person()
        gate = device.gate()
        asking = InteractivePermissionGate(gate, approval_handler=person) if attended else gate
        before = self._contents(repository)

        result = _call(asking, "run_terminal_command", command=command, cwd=str(repository))

        assert self._contents(repository) == before
        assert "Permission Denied" in result
        assert person.asked == []

    @pytest.mark.parametrize(
        ("command", "shown"),
        [
            ("cat note.txt", "original"),
            ("ls", "note.txt"),
            ("find . -name note.txt", "note.txt"),
            ("git log --oneline", "one"),
            ("git show HEAD:note.txt", "original"),
        ],
    )
    def test_a_command_that_reads_still_runs(
        self, device: _Device, repository: Path, command: str, shown: str
    ) -> None:
        device.allow_terminal("cat, ls, find, git")

        result = _call(device.gate(), "run_terminal_command", command=command, cwd=str(repository))

        assert shown in result

    def test_a_shell_script_is_refused_even_when_a_person_would_approve(
        self, device: _Device, repository: Path
    ) -> None:
        device.allow_terminal()
        person = _Person()
        gate = InteractivePermissionGate(device.gate(), approval_handler=person)

        result = _call(gate, "run_shell_script", script="echo x > new", cwd=str(repository))

        assert not (repository / "new").exists()
        assert "Permission Denied" in result
        assert person.asked == []

    def test_the_terminal_stays_off_unless_the_user_turned_it_on(self, device: _Device) -> None:
        result = _call(device.gate(), "run_terminal_command", command="ls")

        assert "Terminal access is disabled" in result
