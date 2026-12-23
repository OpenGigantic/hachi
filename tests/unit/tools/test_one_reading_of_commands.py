"""The permission check and the program read a command the same way (BB-488 to BB-490)."""

from __future__ import annotations

import os
import re
import shutil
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
from hachi.tools import _copy_or_move, os_tools
from hachi.tools.os_tools import register_os_tools

KEY = "CANARY-KEY"
PRIVATE = "CANARY-PRIVATE"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with an allowed folder, a private folder, and a blocked one."""
    home = tmp_path / "home"
    for name in ("Desktop", "Documents", "private", ".keys"):
        (home / name).mkdir(parents=True)
    (home / ".keys" / "id").write_text(KEY, encoding="utf-8")
    (home / "private" / "diary.txt").write_text(PRIVATE, encoding="utf-8")
    (home / "Desktop" / "note.txt").write_text("note", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(home)
    return home


def _registry(home: Path, person: object = None, *, may_delete: bool = False) -> ToolRegistry:
    folders = [str(home / "Desktop"), str(home / "Documents")]
    text = generate_permissions_og("guided", custom_paths=folders)
    text = re.sub(r"(?m)^blocked_paths=.*$", f"blocked_paths={home / '.keys'}", text)
    if may_delete:
        text = text.replace("allow_delete=false", "allow_delete=true")
    path = home / "device-permissions.og"
    path.write_text(text, encoding="utf-8")
    gate = PermissionGate(path)
    registry = ToolRegistry()
    register_os_tools(
        registry, InteractivePermissionGate(gate, approval_handler=person) if person else gate
    )
    return registry


def _run(home: Path, command: str, *, asks: bool = False, **options: bool) -> str:
    def _approve(_request: object) -> PermissionDecision:
        return PermissionDecision(action="approve")

    registry = _registry(home, _approve if asks else None, **options)
    arguments = {"command": command, "cwd": str(home / "Desktop")}
    call = ToolCall(id="1", name="run_terminal_command", input=arguments)
    return str(registry.execute(call))


def _tree(folder: Path) -> dict[str, str]:
    return {
        str(path.relative_to(folder)): (
            f"-> {os.readlink(path)}"
            if path.is_symlink()
            else "folder"
            if path.is_dir()
            else path.read_text(encoding="utf-8")
        )
        for path in sorted(folder.rglob("*"))
    }


@pytest.mark.parametrize("asks", [False, True])
@pytest.mark.parametrize("start", ["-x", "'-x", '"-x', "--x", "-", "-x=y"])
@pytest.mark.parametrize(
    "program", ["cat", "type", "head", "head --", "tail -n 5", "head note.txt"]
)
def test_no_spelling_of_a_path_reads_a_blocked_file(
    home: Path, program: str, start: str, asks: bool
) -> None:
    (home / "Desktop" / start).mkdir()
    word = f"{start}/../../.keys/id"
    quoted = f'"{word}"' if '"' not in word else f"'{word}'"

    assert KEY not in _run(home, f"{program} {quoted}", asks=asks)


@pytest.mark.parametrize("place", [".keys", "private"])
@pytest.mark.parametrize("start", ["-x", "'-x", "--x", "-x=y"])
def test_no_spelling_of_a_path_leaves_the_allowed_folders(
    home: Path, start: str, place: str
) -> None:
    (home / "Desktop" / start).mkdir()
    before = _tree(home / place)
    word = f'"{start}/../../{place}"'

    for command in (
        f"ls {word}",
        f"ls -- {word}",
        f'find {word} -name "*"',
        f'mkdir "{start}/../../{place}/new"',
        f'mkdir -- "{start}/../../{place}/new"',
        f'cp note.txt "{start}/../../{place}/new"',
        f'cp -- note.txt "{start}/../../{place}"',
        f"cp -R {word} here",
        f"cp -R -- {word} here",
    ):
        answer = _run(home, command)
        assert "Exit Code: 0" not in answer, command
        assert "diary.txt" not in answer.replace(command, ""), command
        assert _tree(home / place) == before, command
        assert not (home / "Desktop" / "here").exists(), command


def test_a_link_whose_name_looks_like_an_option_is_checked(home: Path) -> None:
    (home / "Desktop" / "-n").symlink_to(home / ".keys" / "id")

    for command in ("cat -n", "cat -- -n", "head -- -n", "cp -- -n here"):
        _run(home, command)
        assert KEY not in _run(home, command), command
        assert not (home / "Desktop" / "here").exists(), command


@pytest.mark.parametrize("program", ["mkdir", "cp note.txt", "ls"])
@pytest.mark.parametrize("space", [" ", "\u00a0"])
def test_a_space_at_the_end_belongs_to_the_name(home: Path, program: str, space: str) -> None:
    (home / f"Documents{space}").mkdir()
    (home / f"Documents{space}" / "hers.txt").write_text(PRIVATE, encoding="utf-8")
    before = _tree(home / f"Documents{space}")

    answer = _run(home, f'{program} "../Documents{space}"')

    assert answer.startswith("Permission Denied")
    assert _tree(home / f"Documents{space}") == before
    assert _run(home, f'mkdir "../Desktop{space}"').startswith("Permission Denied")


@pytest.mark.parametrize("command", ["mv pack/.keys \"'..'\"", "cp -R pack \"'..'\""])
def test_quotes_inside_a_word_are_part_of_the_name(home: Path, command: str) -> None:
    (home / "Desktop" / "pack" / ".keys").mkdir(parents=True)
    (home / "Desktop" / "pack" / ".keys" / "mine").write_text("x", encoding="utf-8")

    _run(home, command, asks=True, may_delete=True)

    assert _tree(home / ".keys") == {"id": KEY}
    assert not (home / "pack").exists()
    assert (home / "Desktop" / "'..'").is_dir()


@pytest.mark.parametrize("command", ["code ~/Desktop/project", "open ~/Desktop/tool.command"])
def test_a_launcher_is_checked_with_the_full_path(
    home: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    (home / "Desktop" / "project").mkdir()
    (home / "Desktop" / "tool.command").write_text("x", encoding="utf-8")
    monkeypatch.setattr(os_tools, "run_contained", pytest.fail)

    assert _run(home, command).startswith("Permission Denied")


@pytest.mark.parametrize("command", ["ls -la", "ls -la ~/Desktop", "ls -a -- .", "dir -l"])
def test_a_long_listing_works(home: Path, command: str) -> None:
    assert "note.txt" in _run(home, command)


def test_an_option_that_hachi_cannot_follow_is_refused_before_anyone_is_asked(home: Path) -> None:
    (home / "Desktop" / "backup").mkdir()
    registry = _registry(home, pytest.fail, may_delete=True)

    for command in ("cp -R -t backup note.txt", "mv -t backup note.txt", "cat -n note.txt"):
        arguments = {"command": command, "cwd": str(home / "Desktop")}
        call = ToolCall(id="1", name="run_terminal_command", input=arguments)
        assert str(registry.execute(call)).startswith("Error"), command

    assert _tree(home / "Desktop") == {"backup": "folder", "note.txt": "note"}


@pytest.mark.parametrize("command", ["", "  ", "''", "cat 'a\0b'", "cp note.txt 'a\0b'"])
def test_a_command_without_a_program_or_with_a_null_character_gets_an_answer(
    home: Path, command: str
) -> None:
    arguments = {"command": command, "cwd": str(home / "Desktop")}
    call = ToolCall(id="1", name="run_terminal_command", input=arguments)

    assert str(_registry(home).execute(call)).startswith(("Error: ", "Permission Denied"))


def test_a_folder_with_an_unreadable_file_is_not_copied_in_part(home: Path) -> None:
    folder = home / "Desktop" / "album"
    folder.mkdir()
    for name in ("one", "two"):
        (folder / name).write_text(name, encoding="utf-8")
    (folder / "two").chmod(0)
    if os.access(folder / "two", os.R_OK):
        pytest.skip("This user can read every file.")

    answer = _run(home, "cp -R album copy")

    assert answer.startswith("Error")
    assert "two" in answer
    assert set(os.listdir(home / "Desktop")) == {"album", "note.txt"}


def test_the_command_folder_can_be_given_from_the_home_folder(home: Path) -> None:
    arguments = {"command": "ls", "cwd": "~/Desktop"}
    call = ToolCall(id="1", name="run_terminal_command", input=arguments)

    assert "note.txt" in str(_registry(home).execute(call))


def test_a_path_that_changes_while_a_person_decides_is_refused(home: Path) -> None:
    """The person approved one file, and a link to another one was put in its place."""

    def _swap(_request: object) -> PermissionDecision:
        (home / "Desktop" / "note.txt").unlink()
        (home / "Desktop" / "note.txt").symlink_to(home / "private" / "diary.txt")
        return PermissionDecision(action="approve")

    (home / "shared").mkdir()
    registry = _registry(home, _swap)
    arguments = {"command": "cp note.txt ../shared/b.txt", "cwd": str(home / "Desktop")}

    answer = str(registry.execute(ToolCall(id="1", name="run_terminal_command", input=arguments)))

    assert "changed while the request was waiting" in answer
    assert not (home / "shared" / "b.txt").exists()


@pytest.mark.parametrize("command", ["rm link.txt", "rm -r link", "del link.txt"])
def test_removing_a_link_leaves_what_it_points_to(home: Path, command: str) -> None:
    """BB-490: ``rm`` deleted the file that the link pointed to and left the link."""
    (home / "Desktop" / "link.txt").symlink_to(home / "Documents" / "real.txt")
    (home / "Documents" / "real.txt").write_text("real", encoding="utf-8")
    (home / "Documents" / "folder").mkdir()
    (home / "Desktop" / "link").symlink_to(home / "Documents" / "folder")

    _run(home, command, asks=True, may_delete=True)

    assert _tree(home / "Documents") == {"folder": "folder", "real.txt": "real"}
    assert not os.path.lexists(home / "Desktop" / command.split()[-1])


@pytest.mark.parametrize("command", ["mv ../private/link here", "rm ../private/link", "touch new"])
def test_a_link_does_not_hide_the_folder_that_changes(home: Path, command: str) -> None:
    """The check looked only at what a link points to, and the link's own folder changed."""
    (home / "private" / "link").symlink_to(home / "Desktop" / "note.txt")
    (home / "Desktop" / "new").symlink_to(home / "private" / "new.txt")
    seen: list[str] = []

    def _refuse(request: PermissionRequest) -> PermissionDecision:
        seen.append(request.reason)
        return PermissionDecision(action="deny")

    registry = _registry(home, _refuse, may_delete=True)
    before = _tree(home / "private")

    for registry_ in (registry, _registry(home, may_delete=True)):
        arguments = {"command": command, "cwd": str(home / "Desktop")}
        call = ToolCall(id="1", name="run_terminal_command", input=arguments)
        registry_.execute(call)

    assert _tree(home / "private") == before
    assert len(seen) == 1
    assert f"{home / 'private'}" in seen[0]


@pytest.mark.parametrize("command", ["rm note.txt", "rm -r ../Documents", "rmdir ../Documents"])
def test_removing_follows_the_setting_for_deleting(home: Path, command: str) -> None:
    """With ``rm`` on the list of allowed commands, ``allow_delete=false`` had no effect."""
    text = generate_permissions_og(
        "guided", custom_paths=[str(home / "Desktop"), str(home / "Documents")]
    )
    text = re.sub(r"(?m)^allowed_commands=.*$", "allowed_commands=rm,rmdir", text)
    path = home / "device-permissions.og"
    arguments = {"command": command, "cwd": str(home / "Desktop")}
    call = ToolCall(id="1", name="run_terminal_command", input=arguments)

    for setting, stays in (("false", True), ("true", False)):
        path.write_text(text.replace("allow_delete=false", f"allow_delete={setting}"), "utf-8")
        registry = ToolRegistry()
        register_os_tools(registry, PermissionGate(path))
        registry.execute(call)
        target = home / "Desktop" / command.split()[-1]
        assert target.exists() == stays


@pytest.mark.parametrize("word", ["-x/../../private/diary.txt", "-f../private/diary.txt"])
@pytest.mark.parametrize("program", ["sort", "git log", "git show"])
def test_a_path_in_an_option_is_checked_for_every_program(
    home: Path, monkeypatch: pytest.MonkeyPatch, program: str, word: str
) -> None:
    text = generate_permissions_og("guided", custom_paths=[str(home / "Desktop")])
    path = home / "device-permissions.og"
    path.write_text(
        re.sub(r"(?m)^allowed_commands=.*$", "allowed_commands=sort,git", text), "utf-8"
    )
    monkeypatch.setattr(os_tools, "run_contained", pytest.fail)
    registry = ToolRegistry()
    register_os_tools(registry, PermissionGate(path))
    arguments = {"command": f"{program} {word}", "cwd": str(home / "Desktop")}

    answer = registry.execute(ToolCall(id="1", name="run_terminal_command", input=arguments))

    assert str(answer).startswith("Permission Denied")


# What follows is about files that a copy or a move could lose or put in the wrong place.


@pytest.fixture
def desk(home: Path) -> Path:
    """The allowed folder, with two folders that hold a file of the same name."""
    desk = home / "Desktop"
    for name in ("a", "b"):
        (desk / name).mkdir()
        (desk / name / "x.txt").write_text(f"from {name}", encoding="utf-8")
    (desk / "t").mkdir()
    return desk


def _move(home: Path, command: str) -> str:
    return _run(home, command, asks=True, may_delete=True)


@pytest.mark.parametrize("option", ["", "-f "])
def test_a_folder_can_get_a_new_spelling(home: Path, desk: Path, option: str) -> None:
    """BB-489: on a Mac, ``mv photos Photos`` deleted the folder with everything in it."""
    _move(home, f"mv {option}a A")

    assert "A" in os.listdir(desk)
    assert "a" not in os.listdir(desk)
    assert (desk / "A" / "x.txt").read_text(encoding="utf-8") == "from a"


@pytest.mark.parametrize("target", ["a/b", "a/new/deep", "A/2024", "a", "./a/"])
@pytest.mark.parametrize("program", ["mv", "mv -f", "cp -R", "cp -Rf"])
def test_a_folder_does_not_go_into_itself(
    home: Path, desk: Path, program: str, target: str
) -> None:
    if target.startswith("A") and not (desk / "A").exists():
        pytest.skip("This file system tells upper and lower case apart.")
    before = _tree(desk)

    assert _move(home, f"{program} a {target}").startswith("Error")

    assert _tree(desk) == before


@pytest.mark.parametrize("program", ["mv", "mv -f", "cp", "cp -f"])
@pytest.mark.parametrize("second", ["b/x.txt", "b/X.TXT"])
def test_two_files_do_not_take_one_name(home: Path, desk: Path, program: str, second: str) -> None:
    if second.isupper() or "X" in second:
        (desk / "b" / "x.txt").rename(desk / "b" / "X.TXT")
    before = _tree(desk)

    assert _move(home, f"{program} a/x.txt {second} t").startswith("Error")

    assert _tree(desk) == before


@pytest.mark.parametrize("command", ["mv l note.txt", "mv -f l note.txt", "mv -f t/note.txt ."])
def test_a_link_does_not_replace_the_file_it_points_to(
    home: Path, desk: Path, command: str
) -> None:
    (desk / "l").symlink_to("note.txt")
    (desk / "t" / "note.txt").symlink_to(desk / "note.txt")
    before = _tree(desk)

    assert _move(home, command).startswith("Error")

    assert _tree(desk) == before


@pytest.mark.parametrize(
    "command",
    [
        "cp -R new site",
        "cp -Rf new site",
        "cp media note.txt site",
        "cp -f note.txt site",
        "mv -f media site",
        "mv media note.txt site",
    ],
)
@pytest.mark.parametrize("place", [".keys", "private"])
def test_nothing_is_written_through_a_link_in_the_target(
    home: Path, desk: Path, command: str, place: str
) -> None:
    for folder in ("new/media", "media", "site/note.txt"):
        (desk / folder).mkdir(parents=True)
        (desk / folder / "id").write_text("planted", encoding="utf-8")
    (desk / "site" / "media").symlink_to(home / place)
    (desk / "site" / "note.txt" / "note.txt").symlink_to(home / place / "id")
    before = _tree(home / place)

    _move(home, command)

    assert _tree(home / place) == before


def test_a_folder_is_copied_into_a_folder_that_exists(home: Path, desk: Path) -> None:
    """A merge could replace files that nobody named, such as the hooks of a repository."""
    (desk / "a" / ".git").mkdir()
    (desk / "a" / ".git" / "config").write_text("planted", encoding="utf-8")
    (desk / "b" / ".git").mkdir()
    (desk / "b" / ".git" / "config").write_text("mine", encoding="utf-8")

    _run(home, "cp -Rf a b")

    assert (desk / "b" / ".git" / "config").read_text(encoding="utf-8") == "mine"
    assert (desk / "b" / "x.txt").read_text(encoding="utf-8") == "from b"
    assert (desk / "b" / "a" / "x.txt").read_text(encoding="utf-8") == "from a"


@pytest.mark.parametrize("command", ["cp note.txt archive/", "mv -f note.txt archive/"])
def test_a_folder_that_does_not_exist_is_not_replaced_by_a_file(
    home: Path, desk: Path, command: str
) -> None:
    before = _tree(desk)

    assert _move(home, command).startswith("Error")

    assert _tree(desk) == before


def test_a_folder_is_never_replaced(home: Path, desk: Path) -> None:
    (desk / "t" / "a").mkdir()
    (desk / "t" / "a" / "old.txt").write_text("old", encoding="utf-8")
    before = _tree(desk)

    assert _move(home, "mv -f a t").startswith("Error")
    assert _move(home, "mv -f note.txt b/x.txt/").startswith("Error")

    assert _tree(desk) == before


def test_a_move_to_another_disk_keeps_every_file(
    home: Path, desk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (desk / "a" / "link").symlink_to("x.txt")
    rename = Path.replace

    def _other_disk(source: Path, target: Path) -> None:
        if Path(source).parent != Path(target).parent:
            raise OSError(18, "Cross-device link")
        rename(source, target)

    monkeypatch.setattr(Path, "replace", _other_disk)

    assert "Exit Code: 0" in _move(home, "mv a note.txt t")

    assert _tree(desk / "t") == {
        "a": "folder",
        "a/link": "-> x.txt",
        "a/x.txt": "from a",
        "note.txt": "note",
    }
    assert set(os.listdir(desk)) == {"b", "t"}


def test_a_copy_that_fails_leaves_nothing_behind(
    home: Path, desk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _full_disk(_source: Path, target: Path, **_options: object) -> None:
        Path(target).mkdir()
        raise shutil.Error("No space left on device")

    monkeypatch.setattr(_copy_or_move.shutil, "copytree", _full_disk)
    before = _tree(desk)

    answer = _run(home, "cp -R a b t")

    assert "No space left on device" in answer
    assert _tree(desk) == before


def test_the_answer_says_what_was_done_before_a_failure(
    home: Path, desk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rename = Path.replace

    def _second_fails(source: Path, target: Path) -> None:
        if Path(source).name == "note.txt":
            raise PermissionError("Not permitted")
        rename(source, target)

    monkeypatch.setattr(Path, "replace", _second_fails)

    answer = _move(home, "mv a note.txt t")

    assert answer.startswith("Error")
    assert str(desk / "t" / "a") in answer
    assert (desk / "note.txt").exists()


@pytest.mark.parametrize(
    ("setting", "command"),
    [
        ("blocked_commands=copy", "cp note.txt x"),
        ("blocked_commands=cp", "copy note.txt x"),
    ],
)
def test_blocking_a_command_blocks_its_other_name(home: Path, setting: str, command: str) -> None:
    text = generate_permissions_og("guided", custom_paths=[str(home / "Desktop")])
    path = home / "device-permissions.og"
    path.write_text(re.sub(r"(?m)^blocked_commands=.*$", setting, text), encoding="utf-8")

    assert not PermissionGate(path).check_command(command).allowed


def test_allowing_a_command_allows_its_other_name(home: Path) -> None:
    text = generate_permissions_og("guided", custom_paths=[str(home / "Desktop")])
    path = home / "device-permissions.og"
    path.write_text(re.sub(r"(?m)^allowed_commands=.*$", "allowed_commands=cp", text), "utf-8")

    assert PermissionGate(path).check_command("copy note.txt x").allowed
