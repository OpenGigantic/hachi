"""The commands that Hachi carries out itself, used the way that people and models write them."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import threading
import uuid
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

NEEDS_MODES = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="Modes don't close a folder here."
)
ON_A_MAC = pytest.mark.skipif(sys.platform != "darwin", reason="Finder keeps these on a Mac.")


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An allowed folder with two files and a folder, in a home of its own."""
    desk = tmp_path / "Desktop"
    (tmp_path / "Documents").mkdir()
    (desk / "old").mkdir(parents=True)
    for name in ("a.txt", "b.txt", "old/c.txt"):
        (desk / name).write_text(name, encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return desk


def _run(desk: Path, command: str, cwd: str | None = None) -> str:
    """Run a command that a person approves if Hachi asks."""

    def _approve(_request: object) -> PermissionDecision:
        return PermissionDecision(action="approve")

    rules = desk.parent / "device-permissions.og"
    folders = [str(desk), str(desk.parent / "Documents")]
    text = generate_permissions_og("guided", custom_paths=folders)
    rules.write_text(text.replace("allow_delete=false", "allow_delete=true"), encoding="utf-8")
    registry = ToolRegistry()
    gate = InteractivePermissionGate(PermissionGate(rules), approval_handler=_approve)
    register_os_tools(registry, gate)
    arguments = {"command": command, "cwd": str(desk) if cwd is None else cwd}
    return str(registry.execute(ToolCall(id="1", name="run_terminal_command", input=arguments)))


def _tree(folder: Path) -> set[str]:
    return {str(path.relative_to(folder)) for path in folder.rglob("*")}


@pytest.mark.parametrize("word", ["''", '""', ".", "..", "./", "old/.", "old/..", "../Desktop/."])
@pytest.mark.parametrize("program", ["rm -r", "rm -rf", "rmdir", "mv", "mv -f"])
def test_a_word_without_a_name_never_means_a_whole_folder(
    desk: Path, program: str, word: str
) -> None:
    """``rm -r ''`` deleted the folder that the command ran in, with everything in it."""
    before = _tree(desk.parent)
    target = " ../Documents" if program.startswith("mv") else ""

    assert _run(desk, f"{program} {word}{target}").startswith("Error")

    assert _tree(desk.parent) - {"device-permissions.og"} == before


@pytest.mark.parametrize("command", ["cp -R '' ../Documents", "mkdir ''", "touch ''", "cat ''"])
def test_an_empty_word_is_an_error(desk: Path, command: str) -> None:
    before = _tree(desk)

    assert _run(desk, command).startswith("Error")

    assert _tree(desk) == before
    assert _tree(desk.parent / "Documents") == set()


@pytest.mark.parametrize(
    "command", ["cp -fn a.txt b.txt", "cp -n -f a.txt b.txt", "mv -f -n a.txt b.txt"]
)
def test_an_option_that_forbids_replacing_wins(desk: Path, command: str) -> None:
    assert _run(desk, command).startswith("Error")

    assert (desk / "b.txt").read_text(encoding="utf-8") == "b.txt"


def test_a_file_that_appears_during_a_copy_is_kept(
    desk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program saved a file under the same name while Hachi was still copying."""
    choose = uuid.uuid4
    chosen: list[uuid.UUID] = []

    def _choose() -> uuid.UUID:  # Each copy starts under a random name.
        chosen.append(choose())
        if len(chosen) == 2:
            (desk / "old" / "b.txt").write_text("just saved", encoding="utf-8")
        return chosen[-1]

    monkeypatch.setattr(uuid, "uuid4", _choose)

    answer = _run(desk, "cp a.txt b.txt old")

    assert answer.startswith("Error")
    assert str(desk / "old" / "a.txt") in answer
    assert (desk / "old" / "b.txt").read_text(encoding="utf-8") == "just saved"
    assert _tree(desk / "old") == {"a.txt", "b.txt", "c.txt"}


@pytest.mark.parametrize(
    "command",
    [
        "rm a.txt missing.txt b.txt",
        "rm a.txt old",
        "rm a.txt\nrm b.txt",
        "mkdir n1\nmkdir n2",
        "mkdir n1 & mkdir n2",
        "rmdir missing old",
    ],
)
def test_a_command_with_a_mistake_in_it_changes_nothing(desk: Path, command: str) -> None:
    before = _tree(desk)

    assert _run(desk, command).startswith("Error")

    assert _tree(desk) == before


def test_a_removal_that_stops_halfway_says_what_is_gone(
    desk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unlink = Path.unlink

    def _b_is_locked(path: Path, missing_ok: bool = False) -> None:
        if path.name == "b.txt":
            raise PermissionError("Operation not permitted")
        unlink(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", _b_is_locked)

    answer = _run(desk, "rm a.txt b.txt")

    assert answer.startswith("Error")
    assert "Operation not permitted" in answer
    assert str(desk / "a.txt") in answer


def test_a_move_whose_source_stays_says_so(desk: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A move to another disk copied everything, and then a locked file couldn't be deleted."""
    replace = Path.replace

    def _other_disk(source: Path, target: Path) -> Path:
        if source.parent != Path(target).parent:
            raise OSError(18, "Cross-device link")
        return replace(source, target)

    def _locked(_path: object, **_options: object) -> None:
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(Path, "replace", _other_disk)
    monkeypatch.setattr(shutil, "rmtree", _locked)
    monkeypatch.setattr(Path, "unlink", _locked)

    answer = _run(desk, "mv old ../Documents")

    assert answer.startswith("Error")
    assert "complete copy" in answer
    assert str(desk.parent / "Documents" / "old") in answer
    assert (desk.parent / "Documents" / "old" / "c.txt").exists()


@ON_A_MAC
@pytest.mark.parametrize("command", ["cp a.txt new.txt", "cp -R old new.txt", "mv old new.txt"])
def test_finder_tags_are_copied(desk: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    tag = "com.apple.metadata:_kMDItemUserTags"
    for name in ("a.txt", "old", "old/c.txt"):
        subprocess.run(["/usr/bin/xattr", "-w", tag, "Red", desk / name], check=True)
    replace = Path.replace

    def _other_disk(source: Path, target: Path) -> Path:
        if not source.name.endswith(".partial"):
            raise OSError(18, "Cross-device link")
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", _other_disk)

    assert "Exit Code: 0" in _run(desk, command)

    copied = [desk / "new.txt", *(desk / "new.txt").rglob("*")]
    for path in copied:
        shown = subprocess.run(["/usr/bin/xattr", "-p", tag, path], capture_output=True, text=True)
        assert shown.stdout.strip() == "Red", path


@ON_A_MAC
@pytest.mark.parametrize("command", ["cp a.txt new", "cp -R old new"])
def test_something_locked_is_copied_and_leaves_no_rest(desk: Path, command: str) -> None:
    os.chflags(desk / "a.txt", stat.UF_IMMUTABLE)
    os.chflags(desk / "old", stat.UF_IMMUTABLE)
    try:
        answer = _run(desk, command)
    finally:
        os.chflags(desk / "a.txt", 0)
        os.chflags(desk / "old", 0)

    assert "Exit Code: 0" in answer
    assert set(os.listdir(desk)) == {"a.txt", "b.txt", "old", "new"}
    assert not (desk / "new").stat().st_flags & stat.UF_IMMUTABLE


def test_a_replaced_script_can_still_be_run(desk: Path) -> None:
    (desk / "b.txt").chmod(0o755)

    _run(desk, "cp -f a.txt b.txt")

    assert (desk / "b.txt").read_text(encoding="utf-8") == "a.txt"
    assert os.name == "nt" or (desk / "b.txt").stat().st_mode & 0o100


def test_a_removed_folder_goes_with_everything_in_it(desk: Path) -> None:
    assert "Exit Code: 0" in _run(desk, "rm -rf old")
    assert _tree(desk) == {"a.txt", "b.txt"}


@NEEDS_MODES
def test_a_folder_that_is_removed_in_part_is_named(desk: Path) -> None:
    """BB-524: the answer was only "Permission denied", and most of the folder was gone."""
    closed = desk / "old" / "closed"
    closed.mkdir()
    (closed / "d.txt").write_text("d", encoding="utf-8")
    closed.chmod(0)
    try:
        answer = _run(desk, "rm -rf old")
    finally:
        closed.chmod(0o700)

    assert answer.startswith("Error")
    assert "only be removed in part" in answer
    assert (closed / "d.txt").exists()


@pytest.mark.parametrize(
    ("command", "made"),
    [
        ("mv a.txt $HOME/Documents/a.txt", "Documents/a.txt"),
        ("cp a.txt ${HOME}/Documents", "Documents/a.txt"),
        ('mkdir "$HOME/Documents/new"', "Documents/new"),
    ],
)
def test_the_home_variable_means_the_home_folder(desk: Path, command: str, made: str) -> None:
    """``mv`` moved the file into a new folder named ``$HOME`` on the Desktop."""
    assert "Exit Code: 0" in _run(desk, command)

    assert (desk.parent / made).exists()
    assert "$HOME" not in "".join(_tree(desk))


@pytest.mark.parametrize(
    ("command", "hint"),
    [
        ("mv a.txt $TARGET/a.txt", "variable"),
        ("mkdir Photos/{2023,2024}", "brace"),
        ("ls *.pdf", "wildcard"),
        ("mv *.jpg old/", "wildcard"),
        ("rm *.txt", "wildcard"),
        ("cp a.txt *.bak", "wildcard"),
        ("mkdir *", "wildcard"),
        ("cat Mom's list.txt", "quote"),
    ],
)
def test_what_only_a_shell_can_do_is_explained(desk: Path, command: str, hint: str) -> None:
    before = _tree(desk)

    answer = _run(desk, command)

    assert answer.startswith("Error")
    assert hint in answer
    assert _tree(desk) == before


@pytest.mark.parametrize("name", ["100% done.txt", "A; B.txt", "a|b.txt", "x^2.txt", "Q&A.txt"])
def test_quotes_allow_every_sign_in_a_name(desk: Path, name: str) -> None:
    if os.name == "nt" and "|" in name:
        pytest.skip("Windows doesn't allow this name.")
    (desk / name).write_text("x", encoding="utf-8")

    assert "Exit Code: 0" in _run(desk, f'mv "{name}" old')

    assert (desk / "old" / name).exists()


def test_a_listing_can_be_sorted_and_shows_sizes_and_dates(desk: Path) -> None:
    """``ls -lt`` looked like any other listing, so the "newest" file was a wrong one."""
    (desk / "a.txt").write_text("x" * 5_000, encoding="utf-8")
    os.utime(desk / "a.txt", (1_000_000_000, 1_000_000_000))
    os.utime(desk / "b.txt", (1_100_000_000, 1_100_000_000))
    os.utime(desk / "old", (1_050_000_000, 1_050_000_000))

    def _order(answer: str) -> list[str]:
        names = sorted(("a.txt", "b.txt", "old"), key=answer.rindex)
        return names

    assert _order(_run(desk, "ls -t")) == ["b.txt", "old", "a.txt"]
    assert _order(_run(desk, "ls -ltr")) == ["a.txt", "old", "b.txt"]
    assert _order(_run(desk, "ls -S"))[0] == "a.txt"
    shown = _run(desk, "ls -lah")
    assert "5,000 bytes" in shown
    assert "2001-09-0" in shown


def test_changing_the_folder_says_that_nothing_changed(desk: Path) -> None:
    """``cd old`` answered with exit code 0, and the next command ran where it always does."""
    answer = _run(desk, "cd old")

    assert answer.startswith("Error")
    assert "cwd" in answer


def test_a_relative_folder_starts_from_the_default_folder(desk: Path) -> None:
    assert "c.txt" in _run(desk, "ls", cwd="old")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Windows has no named pipes.")
def test_a_named_pipe_does_not_make_hachi_wait_forever(desk: Path) -> None:
    os.mkfifo(desk / "pipe")
    answers: list[str] = []

    thread = threading.Thread(target=lambda: answers.append(_run(desk, "cat pipe")), daemon=True)
    thread.start()
    thread.join(5)

    assert answers
    assert answers[0].startswith("Error")


def test_a_folder_that_exists_is_not_called_new(desk: Path) -> None:
    answer = _run(desk, "mkdir -p old new")

    assert "Exit Code: 0" in answer
    assert f"Created: {desk / 'new'}" in answer
    assert f"Already there: {desk / 'old'}" in answer


@pytest.mark.parametrize("command", ["rm a.txt/", "mv -f a.txt b.txt/.", "cat a.txt/"])
def test_a_file_is_not_taken_for_a_folder(desk: Path, command: str) -> None:
    before = _tree(desk)

    assert _run(desk, command).startswith("Error")

    assert _tree(desk) == before


def test_removing_with_force_accepts_what_is_already_gone(desk: Path) -> None:
    assert "Exit Code: 0" in _run(desk, "rm -f missing.txt a.txt")
    assert _tree(desk) == {"b.txt", "old", "old/c.txt"}


@pytest.mark.skipif(sys.platform not in {"darwin", "win32"}, reason="Linux tells case apart.")
@pytest.mark.parametrize("command", ["ls ~/desktop", "cp a.txt ~/documents"])
def test_an_allowed_folder_is_open_in_every_spelling_of_its_name(desk: Path, command: str) -> None:
    if not (desk.parent / "desktop").exists():
        pytest.skip("This disk tells upper and lower case apart.")
    rules = desk.parent / "device-permissions.og"
    folders = [str(desk), str(desk.parent / "Documents")]
    rules.write_text(generate_permissions_og("guided", custom_paths=folders), encoding="utf-8")
    registry = ToolRegistry()
    register_os_tools(registry, PermissionGate(rules))
    arguments = {"command": command, "cwd": str(desk)}

    answer = registry.execute(ToolCall(id="1", name="run_terminal_command", input=arguments))

    assert "Exit Code: 0" in str(answer)


def _large(path: Path, *, end: str) -> None:
    """Write a file over the size limit that takes no room on most disks."""
    with path.open("wb") as data:
        data.write(b"first\nsecond\n")
        data.seek(60 * 1024 * 1024)
        data.write(f"\n{end}".encode())


def test_a_large_file_can_be_copied(desk: Path) -> None:
    """The size limit is for text that Hachi reads, and a copy shows none (BB-517)."""
    _large(desk / "film.mov", end="last\n")

    assert "Exit Code: 0" in _run(desk, "cp film.mov old")

    assert (desk / "old" / "film.mov").stat().st_size == (desk / "film.mov").stat().st_size


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("head -n 2 server.log", "first\nsecond\n"),
        ("head -c 5 server.log", "first"),
        ("tail -n 2 server.log", "one before\nlast\n"),
        ("tail -c 5 server.log", "last\n"),
    ],
)
def test_the_ends_of_a_large_file_can_be_read(desk: Path, command: str, shown: str) -> None:
    _large(desk / "server.log", end="one before\nlast\n")

    output = _run(desk, command).partition("--- STDOUT ---\n")[2]

    assert output.partition("\n<<<UNTRUSTED")[0].rstrip("\n") == shown.rstrip("\n")


@pytest.mark.parametrize(
    "command", ["head -n 9", "head -c 99999999", "tail -n 99", "tail -c 99999999"]
)
def test_a_part_of_a_large_file_stays_small(desk: Path, command: str) -> None:
    """A line can be as long as the file, and all of it would be in memory at once."""
    _large(desk / "server.log", end="last\n")

    assert len(_run(desk, f"{command} server.log")) < 6_000_000


@pytest.mark.parametrize("command", ["cat server.log", "tail -n +2 server.log"])
def test_the_size_limit_holds_for_a_whole_file(desk: Path, command: str) -> None:
    _large(desk / "server.log", end="last\n")

    assert "exceeds max_file_size_mb" in _run(desk, command)


@pytest.mark.parametrize("command", ["cat", "head -n 5", "tail -n 5", "tail -n +1"])
@pytest.mark.parametrize("encoding", ["utf-8", "cp1252"])
def test_an_older_text_file_is_shown_as_it_was_written(
    desk: Path, command: str, encoding: str
) -> None:
    """BB-525: only ``read_file`` could read what an older Windows program saved."""
    (desk / "a.txt").write_bytes("Crème brûlée, 5 €\r\n".encode(encoding))

    answer = _run(desk, f"{command} a.txt")

    assert "Crème brûlée, 5 €\n" in answer
    assert "\r" not in answer


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("tail -c +0 a.txt", "a.txt"),
        ("head -n 0 a.txt", ""),
        ("head -n 99999999999999999999 a.txt", "a.txt"),
        ("tail -n 99999999999999999999 a.txt", "a.txt"),
        ("tail -n +99999999999999999999 a.txt", ""),
        ("tail -c +99999999999999999999 a.txt", ""),
        ("tail -c 99999999999999999999 a.txt", "a.txt"),
    ],
)
def test_every_number_of_lines_has_an_answer(desk: Path, command: str, shown: str) -> None:
    answer = _run(desk, command)

    assert "Error" not in answer
    assert ("a.txt" in answer) == bool(shown)


@NEEDS_MODES
def test_a_file_that_can_only_be_written_is_written(desk: Path) -> None:
    (desk / "a.txt").chmod(0o200)
    rules = desk.parent / "device-permissions.og"
    rules.write_text(generate_permissions_og("guided", custom_paths=[str(desk)]), encoding="utf-8")
    registry = ToolRegistry()
    register_os_tools(registry, PermissionGate(rules))
    arguments = {"path": str(desk / "a.txt"), "content": "new"}

    answer = registry.execute(ToolCall(id="1", name="write_file", input=arguments))

    (desk / "a.txt").chmod(0o600)
    assert "Successfully" in str(answer)
    assert (desk / "a.txt").read_text(encoding="utf-8") == "new"


@pytest.mark.parametrize(
    ("command", "way_out", "is_calculation"),
    [
        ("cd old && python3 -m unittest", "Give the folder as cwd", False),
        ("cd 'my notes'; sort a.txt", "Give the folder as cwd", True),
        ("make test 2>&1", "Leave out 2>&1", False),
        ("make test 2> /dev/null", "Leave out 2>", False),
        ("sort a.txt 2>/dev/null | head", "query_file", True),
        ("cd old && make && make test", "single executable", False),
    ],
)
def test_a_refused_shell_command_names_the_way_out(
    desk: Path, command: str, way_out: str, is_calculation: bool
) -> None:
    """BB-847: such a command was refused with advice about calculations, or with none."""
    answer = _run(desk, command)

    assert "Shell operators are not allowed" in answer
    assert way_out in answer
    assert ("query_file" in answer) is is_calculation


@pytest.mark.skipif(os.name == "nt", reason="A program has another form on Windows.")
@pytest.mark.parametrize(("name", "other"), [("python", "python3"), ("pip3", "pip")])
def test_a_program_under_another_name_is_named(
    desk: Path, monkeypatch: pytest.MonkeyPatch, name: str, other: str
) -> None:
    """BB-847: a Mac has python3 and no python, and each coding chat ran into that."""
    programs = desk.parent / "bin"
    programs.mkdir()
    (programs / other).write_text("#!/bin/sh\n", "utf-8")
    (programs / other).chmod(0o755)
    monkeypatch.setenv("PATH", str(programs))

    answer = _run(desk, f"{name} --version")

    assert f"There is no program '{name}' on this computer" in answer
    assert f"Use {other}." in answer


@pytest.mark.skipif(os.name == "nt", reason="Windows reads no first line.")
def test_a_script_that_nothing_can_run_is_explained(desk: Path) -> None:
    script = desk / "check"
    script.write_text("#!/nowhere/python\n", "utf-8")
    script.chmod(0o755)

    assert "The program in the first line of './check'" in _run(desk, "./check")


def test_a_missing_program_is_named(desk: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(desk))

    answer = _run(desk, "pandoc a.md")

    assert answer.startswith("Error: There is no program 'pandoc' on this computer.")
