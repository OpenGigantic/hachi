"""Copying and moving files through run_terminal_command."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import (
    InteractivePermissionGate,
    PermissionDecision,
    PermissionGate,
    generate_permissions_og,
)
from hachi.tools.os_tools import register_os_tools


@pytest.fixture
def files(tmp_path: Path) -> Path:
    """An allowed folder with two files and a folder for them."""
    folder = tmp_path / "Documents"
    (folder / "done").mkdir(parents=True)
    for name in ("a.txt", "b.txt"):
        (folder / name).write_text(name, encoding="utf-8")
    return folder


def _run(files: Path, command: str, *, may_delete: bool = True) -> str:
    text = generate_permissions_og("guided", custom_paths=[str(files)])
    if may_delete:
        text = text.replace("allow_delete=false", "allow_delete=true")
    permissions = files.parent / "device-permissions.og"
    permissions.write_text(text, encoding="utf-8")
    registry = ToolRegistry()
    register_os_tools(registry, PermissionGate(permissions))
    arguments = {"command": command, "cwd": str(files)}
    call = ToolCall(id="1", name="run_terminal_command", input=arguments)
    return str(registry.execute(call))


def _names(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir()}


@pytest.mark.parametrize("command", ["mv a.txt b.txt done", "move a.txt b.txt done/"])
def test_every_named_file_is_moved(files: Path, command: str) -> None:
    """BB-482: only the last file was moved, and the answer said that it worked."""
    result = _run(files, command)

    assert _names(files / "done") == {"a.txt", "b.txt"}
    assert _names(files) == {"done"}
    assert "a.txt" in result
    assert "b.txt" in result


@pytest.mark.parametrize("command", ["cp a.txt b.txt done", "copy -p a.txt b.txt done"])
def test_every_named_file_is_copied(files: Path, command: str) -> None:
    _run(files, command, may_delete=False)

    assert _names(files / "done") == {"a.txt", "b.txt"}
    assert _names(files) == {"a.txt", "b.txt", "done"}


@pytest.mark.parametrize("command", ["cp a.txt b.txt", "mv a.txt b.txt", "mv a.txt b.txt done"])
def test_an_existing_file_is_not_replaced_unasked(files: Path, command: str) -> None:
    """BB-482: a copy or a move replaced a file that had the same name."""
    (files / "done" / "b.txt").write_text("older", encoding="utf-8")

    result = _run(files, command)

    assert result.startswith("Error")
    assert "already exists" in result
    assert (files / "a.txt").read_text(encoding="utf-8") == "a.txt"
    assert (files / "b.txt").read_text(encoding="utf-8") == "b.txt"
    assert (files / "done" / "b.txt").read_text(encoding="utf-8") == "older"


def test_a_file_is_replaced_when_the_command_says_so(files: Path) -> None:
    _run(files, "cp -f a.txt b.txt")

    assert (files / "b.txt").read_text(encoding="utf-8") == "a.txt"


@pytest.mark.parametrize("command", ["mv a.txt b.txt missing/new", "cp a.txt b.txt missing"])
def test_several_files_need_a_folder(files: Path, command: str) -> None:
    result = _run(files, command)

    assert result.startswith("Error")
    assert _names(files) == {"a.txt", "b.txt", "done"}


def test_a_name_that_only_differs_in_case_can_be_changed(files: Path) -> None:
    _run(files, "mv a.txt A.txt")

    assert "A.txt" in _names(files)


@pytest.mark.parametrize("command", ["mv -f a.txt b.txt", "move -f a.txt b.txt"])
def test_replacing_a_file_by_a_move_needs_the_permission_to_delete(
    files: Path, command: str
) -> None:
    result = _run(files, command, may_delete=False)

    assert "Delete operations are disabled" in result
    assert "a.txt" in _names(files)


@pytest.mark.parametrize("command", ["cp a.txt ../stolen.txt", "cp ../key.txt done"])
def test_copying_stays_inside_the_allowed_folders(files: Path, command: str) -> None:
    (files.parent / "key.txt").write_text("CANARY", encoding="utf-8")

    result = _run(files, command)

    assert result.startswith("Permission Denied")
    assert not (files.parent / "stolen.txt").exists()
    assert not list((files / "done").iterdir())


def test_a_copied_folder_keeps_its_links_as_links(files: Path) -> None:
    """BB-482: a copy held the text of a private file that a link in the folder pointed to."""
    (files.parent / "key.txt").write_text("CANARY", encoding="utf-8")
    (files / "done" / "link").symlink_to(files.parent / "key.txt")

    _run(files, "cp -R done copy")

    assert (files / "copy" / "link").is_symlink()


@pytest.mark.parametrize("there", [True, False])
def test_a_copy_never_writes_through_a_link(files: Path, there: bool) -> None:
    outside = files.parent / "outside.txt"
    if there:
        outside.write_text("mine", encoding="utf-8")
    (files / "done" / "a.txt").symlink_to(outside)

    for command in ("cp a.txt done", "cp -f a.txt done"):
        assert "Exit Code: 0" not in _run(files, command)

    assert outside.exists() == there
    assert not there or outside.read_text(encoding="utf-8") == "mine"
    assert (files / "done" / "a.txt").is_symlink()


@pytest.mark.parametrize("command", ["cat ~/Documents/a.txt", "find ~/Documents -name a.txt"])
def test_the_short_form_of_the_home_folder_works(
    files: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setenv("HOME", str(files.parent))
    monkeypatch.setenv("USERPROFILE", str(files.parent))

    assert "a.txt" in _run(files, command)
    assert "Exit Code: 0" in _run(files, command)


def test_a_word_that_only_starts_like_a_home_folder_stays_as_it_is(files: Path) -> None:
    assert "~nobody-here" in _run(files, "echo ~nobody-here")


@pytest.mark.parametrize("program", ["cp -R", "copy", "mv", "move"])
@pytest.mark.parametrize("asks", [False, True])
@pytest.mark.parametrize(
    "words", ["pack/.keys {home}", "pack/.keys ..", "pack/. ..", "pack/. {home}"]
)
def test_a_blocked_folder_that_does_not_exist_yet_cannot_be_created(
    files: Path, program: str, asks: bool, words: str
) -> None:
    """BB-484: `move` and `copy` could create ~/.ssh with contents that the user never saw."""
    home = files.parent
    (files / "pack" / ".keys").mkdir(parents=True)
    (files / "pack" / ".keys" / "authorized_keys").write_text("mine", encoding="utf-8")
    text = generate_permissions_og("guided", custom_paths=[str(home)])
    text = re.sub(r"(?m)^blocked_paths=.*$", f"blocked_paths={home / '.keys'}", text)
    permissions = home / "device-permissions.og"
    permissions.write_text(text.replace("allow_delete=false", "allow_delete=true"), "utf-8")
    base = PermissionGate(permissions)
    approve = PermissionDecision(action="approve")
    gate = InteractivePermissionGate(base, lambda _request: approve) if asks else base
    registry = ToolRegistry()
    register_os_tools(registry, gate)
    arguments = {"command": f"{program} {words.format(home=home)}", "cwd": str(files)}

    result = registry.execute(ToolCall(id="1", name="run_terminal_command", input=arguments))

    assert str(result).startswith("Permission Denied")
    assert not (home / ".keys").exists()
