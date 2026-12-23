"""The folder that a terminal command runs in when the call names none."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools.os_tools import register_os_tools


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home that Hachi was started in, with one allowed folder and a private one."""
    for name in ("Documents", "private"):
        (tmp_path / name).mkdir()
    (tmp_path / "Documents" / "plan.txt").write_text("plan", encoding="utf-8")
    (tmp_path / "private" / "key.txt").write_text("CANARY", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _gate(home: Path, tier: str = "guided") -> PermissionGate:
    file = home / "device-permissions.og"
    text = generate_permissions_og(tier, custom_paths=[str(home / "Documents")])
    file.write_text(text, encoding="utf-8")
    return PermissionGate(file)


def _run(gate: PermissionGate, command: str, **more: str) -> str:
    registry = ToolRegistry()
    register_os_tools(registry, gate)
    call = ToolCall(id="1", name="run_terminal_command", input={"command": command, **more})
    return str(registry.execute(call))


@pytest.mark.parametrize("named", [{}, {"cwd": "."}, {"cwd": ""}])
def test_a_command_works_when_hachi_started_outside_the_allowed_folders(
    home: Path, named: dict[str, str]
) -> None:
    """BB-481: started in the home folder, Hachi refused even to list Documents."""
    gate = _gate(home)

    assert "plan.txt" in _run(gate, f"ls {home / 'Documents'}", **named)
    assert str(home / "Documents") in _run(gate, "cd", **named)


def test_a_new_folder_without_a_place_goes_into_the_allowed_folder(home: Path) -> None:
    _run(_gate(home), "mkdir ideas")

    assert (home / "Documents" / "ideas").is_dir()
    assert not (home / "ideas").exists()


def test_the_model_learns_where_its_commands_run(home: Path) -> None:
    prompt = _gate(home).get_system_prompt_injection()

    assert f"Commands run in {home / 'Documents'}" in prompt


@pytest.mark.parametrize(
    "command",
    [
        "ls ..",
        "ls ../private",
        "cat ../private/key.txt",
        "find ..",
        "find ../private -name key.txt",
        "head ../private/key.txt",
        "move plan.txt ../private/plan.txt",
        "copy ../private/key.txt key.txt",
        "mkdir ../private/new",
        "git -C ../private status",
    ],
)
def test_the_way_out_of_the_allowed_folder_stays_closed(home: Path, command: str) -> None:
    gate = _gate(home)
    before = sorted(home.rglob("*"))

    unnamed = _run(gate, command)

    assert unnamed.startswith("Permission Denied")
    assert unnamed == _run(gate, command, cwd=str(home / "Documents"))
    assert sorted(home.rglob("*")) == before


def test_a_folder_that_the_call_names_is_still_checked(home: Path) -> None:
    refusal = _run(_gate(home), "ls", cwd=str(home))

    assert refusal.startswith("Permission Denied")
    assert "Set cwd to an allowed folder" in refusal
    assert "permissions --allow" not in refusal  # That would open the whole home folder.


@pytest.mark.parametrize(("tier", "start"), [("guided", "Documents/work"), ("unrestricted", ".")])
def test_a_command_stays_where_hachi_started_if_that_is_allowed(
    home: Path, monkeypatch: pytest.MonkeyPatch, tier: str, start: str
) -> None:
    (home / start).mkdir(exist_ok=True)
    monkeypatch.chdir(home / start)

    assert str((home / start).resolve()) in _run(_gate(home, tier), "cd").splitlines()
