"""A move within the allowed folders that replaces nothing doesn't count as deleting."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import (
    AskBeforePolicy,
    InteractivePermissionGate,
    PermissionDecision,
    PermissionGate,
    PermissionRequest,
    PermissionResult,
    SwitchGate,
    generate_permissions_og,
)
from hachi.tools.os_tools import register_os_tools

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

NEEDS_LINKS = pytest.mark.skipif(os.name == "nt", reason="Windows needs a right to make links.")


def _nothing() -> None:
    """Leave everything as it is."""


class _BusyGate(PermissionGate):
    """The real rules, on a computer where something happens after a number of checks."""

    meanwhile: Callable[[], None] = staticmethod(_nothing)
    checks_before = 0
    _is_reviewing = False

    def check_command(self, command: str, cwd: str | None = None) -> PermissionResult:
        self._is_reviewing = True
        self._pass_time()
        return super().check_command(command, cwd)

    def check_path(self, path: str, operation: str) -> PermissionResult:
        result = super().check_path(path, operation)
        if self._is_reviewing:  # And not still looking for the folder of the command.
            self._pass_time()
        return result

    def _pass_time(self) -> None:
        if self.checks_before == 0:
            self.meanwhile()
        self.checks_before -= 1


class _Computer:
    """A home with two allowed folders, a private one, and a blocked one.

    The rules are the defaults of the guided tier, which don't allow deleting.
    """

    def __init__(self, home: Path) -> None:
        self.home = home
        self.desk = home / "Desktop"
        self.allowed: Sequence[str] = ("Desktop", "Documents")
        self.rules = {"blocked_paths": str(home / ".keys")}
        self.tier = "guided"
        self.asked: list[PermissionRequest] = []
        self.answer = PermissionDecision(action="deny", rationale="said the test")
        self.meanwhile: Callable[[], None] = _nothing
        self.checks_before = 0
        for name in (
            *("Desktop/a.txt", "Desktop/b.txt", "Desktop/two words.txt", "Desktop/it's.txt"),
            *("Desktop/old/c.txt", "Documents/letter.txt", "private/diary.txt", ".keys/id"),
            ".Trash/thrown away.txt",
        ):
            self.write(name)

    def write(self, name: str, text: str = "") -> Path:
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text or f"was {name}", encoding="utf-8")
        return path

    def run(self, command: str, *, asks: bool = False) -> str:
        """Run a command on the desktop, with or without somebody who can be asked."""
        folders = [str(self.home / name) for name in self.allowed]
        is_open = self.tier == "unrestricted"  # Its rules allow every folder.
        text = generate_permissions_og(self.tier, custom_paths=None if is_open else folders)
        for key, value in self.rules.items():
            text = re.sub(rf"(?m)^{key}=.*$", f"{key}={value}", text)
        path = self.home / "device-permissions.og"
        path.write_text(text, encoding="utf-8")

        def _decide(request: PermissionRequest) -> PermissionDecision:
            self.asked.append(request)
            self.meanwhile()
            return self.answer

        gate = _BusyGate(path, asks=AskBeforePolicy(delete_files=is_open))
        if not asks:
            gate.meanwhile, gate.checks_before = self.meanwhile, self.checks_before
        kind = SwitchGate if is_open else InteractivePermissionGate
        registry = ToolRegistry()
        register_os_tools(registry, kind(gate, approval_handler=_decide) if asks else gate)
        arguments = {"command": command, "cwd": str(self.desk)}
        return str(registry.execute(ToolCall(id="1", name="run_terminal_command", input=arguments)))

    def files(self) -> dict[str, str]:
        """Return what is in the home, by path, without the file of the rules."""
        return {
            str(path.relative_to(self.home)): f"-> {os.readlink(path)}"
            if path.is_symlink()
            else path.read_text(encoding="utf-8")
            for path in sorted(self.home.rglob("*"))
            if (path.is_symlink() or path.is_file()) and path.name != "device-permissions.og"
        }

    def refuses(self, command: str) -> None:
        """Check that *command* needs a person, and changes nothing without one."""
        before = self.files()
        assert self.run(command).startswith("Permission Denied"), command
        assert self.run(command, asks=True) == "Permission Denied: said the test", command
        assert len(self.asked) == 1, command
        assert self.files() == before, command


@pytest.fixture
def computer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Computer:
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(home)
    return _Computer(home)


@pytest.mark.parametrize(
    ("command", "moved"),
    [
        ("mv a.txt new.txt", {"a.txt": "new.txt"}),
        ("mv 'two words.txt' \"three more words.txt\"", {"two words.txt": "three more words.txt"}),
        ('mv "it\'s.txt" its.txt', {"it's.txt": "its.txt"}),
        ("mv old/../a.txt ./old/../new.txt", {"a.txt": "new.txt"}),
        ("mv ~/Desktop/a.txt ~/Documents/", {"a.txt": "../Documents/a.txt"}),
        ("mv ../Documents/letter.txt .", {"../Documents/letter.txt": "letter.txt"}),
        ("mv a.txt b.txt old", {"a.txt": "old/a.txt", "b.txt": "old/b.txt"}),
        ("mv a.txt 2026/may/plan.txt", {"a.txt": "2026/may/plan.txt"}),
        ("mv old older", {"old/c.txt": "older/c.txt"}),
        ("mv old older/", {"old/c.txt": "older/c.txt"}),
        ("mv old/ 2026/may/", {"old/c.txt": "2026/may/c.txt"}),
        ("mv a.txt A.txt", {"a.txt": "A.txt"}),
        ("mv old OLD", {"old/c.txt": "OLD/c.txt"}),
        ("mv -f a.txt new.txt", {"a.txt": "new.txt"}),
        ("mv -nv -- a.txt new.txt", {"a.txt": "new.txt"}),
        ("move a.txt new.txt", {"a.txt": "new.txt"}),
    ],
)
@pytest.mark.parametrize("asks", [False, True])
def test_a_move_within_the_allowed_folders_needs_nobody(
    computer: _Computer, command: str, moved: dict[str, str], asks: bool
) -> None:
    before = computer.files()

    answer = computer.run(command, asks=asks)

    assert "Exit Code: 0" in answer
    assert computer.asked == []
    names = {
        os.path.normpath(f"Desktop/{old}"): os.path.normpath(f"Desktop/{new}")
        for old, new in moved.items()
    }
    assert computer.files() == {names.get(name, name): text for name, text in before.items()}


def test_an_ordinary_folder_that_is_called_trash_can_get_another_name(computer: _Computer) -> None:
    """BB-1142: the places were judged for ``papers/trash``, which looks like a trash."""
    computer.write("Desktop/trash/list.txt")

    assert "Exit Code: 0" in computer.run("mv trash papers")
    assert (computer.desk / "papers" / "list.txt").exists()


@NEEDS_LINKS
def test_only_a_real_folder_gets_a_name_with_a_slash(computer: _Computer) -> None:
    (computer.desk / "l").symlink_to("old")

    assert "isn't a folder" in computer.run("mv l new/")
    assert (computer.desk / "l").is_symlink()


def test_a_move_that_fails_leaves_no_new_folder(computer: _Computer) -> None:
    """BB-1148: the folders were made before the move, and stayed after it failed."""
    before = sorted(os.listdir(computer.desk))

    assert computer.run(f"mv a.txt 2026/may/{'x' * 300}").startswith("Error")

    assert sorted(os.listdir(computer.desk)) == before


def test_an_allowed_folder_can_be_named_in_another_spelling(computer: _Computer) -> None:
    if not (computer.home / "documents").exists():
        pytest.skip("This file system tells upper and lower case apart.")

    assert "Exit Code: 0" in computer.run("mv a.txt ../documents/a.txt")
    assert (computer.home / "Documents" / "a.txt").exists()


@NEEDS_LINKS
def test_a_move_through_a_link_that_stays_in_the_folders_needs_nobody(computer: _Computer) -> None:
    (computer.desk / "l").symlink_to("old")

    assert "Exit Code: 0" in computer.run("mv l/c.txt here.txt")
    assert (computer.desk / "here.txt").exists()


@pytest.mark.parametrize("name", ["film.mov", "Holiday.mov"])
def test_a_large_file_can_get_another_name(computer: _Computer, name: str) -> None:
    """BB-1143: another spelling counted as writing to the large file that has the name."""
    computer.write("Desktop/holiday.mov")
    computer.rules["max_file_size_mb"] = "0"

    assert "Exit Code: 0" in computer.run(f"mv holiday.mov {name}")
    assert name in os.listdir(computer.desk)


@pytest.mark.parametrize(
    "command",
    [
        "mv -f a.txt b.txt",
        "mv -f a.txt old",
        "mv -f b.txt a.txt old",
        "mv a.txt ../private/",
        "mv a.txt ../private/new.txt",
        "mv a.txt ../new.txt",
        "mv a.txt b.txt ../private",
        "mv ../private/diary.txt .",
        "mv ../private/diary.txt a.txt old",
        "mv ../Documents old",
        "mv ../Desktop ../Documents/Desktop",
        "mv ~/Desktop ~/Documents/",
        "mv a.txt ~/.Trash/",
        "mv a.txt /dev/null",
        "ren a.txt new.txt",
        "rename a.txt new.txt",
        "git mv a.txt new.txt",
        "bash -c 'mv a.txt new.txt'",
        "env mv a.txt new.txt",
        "find . -name a.txt -exec mv {} new.txt +",
        "python3 -c \"import os; os.rename('a.txt', 'new.txt')\"",
    ],
)
def test_other_moves_still_need_a_person(computer: _Computer, command: str) -> None:
    computer.write("Desktop/old/a.txt")

    computer.refuses(command)


@pytest.mark.parametrize("command", ["mv work job", "mv work/2026 old", "mv shared/ours old"])
def test_a_folder_that_was_allowed_by_name_stays_in_its_place(
    computer: _Computer, command: str
) -> None:
    computer.write("Desktop/work/2026/plan.txt")
    computer.write("Desktop/shared/ours/now/plan.txt")
    computer.allowed = ("Desktop", "Desktop/work", "Desktop/work/2026", "Desktop/shared/ours/now")

    computer.refuses(command)


@pytest.mark.parametrize("goal", [".Trash", ".Trash/", "~/.trash/a.txt", "bin", "Trash/files"])
def test_the_trash_is_no_place_to_keep_a_file(computer: _Computer, goal: str) -> None:
    (computer.home / "Trash" / "files").mkdir(parents=True)
    if goal == "bin":
        if os.name == "nt":
            pytest.skip("Windows needs a right to make links.")
        (computer.home / "bin").symlink_to(computer.home / ".Trash")
    computer.allowed, computer.desk = ("",), computer.home
    computer.rules["blocked_paths"] = ""

    computer.refuses(f"mv Desktop/a.txt {goal}")


@NEEDS_LINKS
@pytest.mark.parametrize(
    "command", ["mv out/diary.txt .", "mv a.txt out", "mv a.txt out/", "mv out old", "mv gone old"]
)
def test_a_link_is_no_way_out_of_the_folders(computer: _Computer, command: str) -> None:
    (computer.desk / "out").symlink_to(computer.home / "private")
    (computer.desk / "gone").symlink_to(computer.home / "private" / "nothing")

    computer.refuses(command)


@NEEDS_LINKS
@pytest.mark.parametrize("target", ["../b.txt", "../.keys", "../data"])
def test_a_link_is_judged_by_where_it_points_from_its_new_place(
    computer: _Computer, target: str
) -> None:
    """BB-1147: only the place counted that the link led to before the move."""
    computer.allowed = ("Desktop", "repo")
    (computer.home / "data").symlink_to("repo/.git")
    (computer.desk / "old" / "l").symlink_to(target)

    computer.refuses("mv old/l l")


@NEEDS_LINKS
@pytest.mark.parametrize(
    ("target", "command"),
    [("../b.txt", "mv old/l 2026/l"), ("../Documents", "mv old/l l"), ("c.txt", "mv old/l l2")],
)
def test_a_link_that_stays_in_the_folders_moves_without_a_question(
    computer: _Computer, target: str, command: str
) -> None:
    (computer.desk / "old" / "l").symlink_to(target)

    assert "Exit Code: 0" in computer.run(command)
    assert not (computer.desk / "old" / "l").is_symlink()


@NEEDS_LINKS
@pytest.mark.parametrize("command", ["mv rules old", "mv hop old"])
@pytest.mark.parametrize("kind", ["allowed", "blocked"])
def test_a_folder_stays_if_a_rule_leads_through_a_link_in_it(
    computer: _Computer, kind: str, command: str
) -> None:
    """BB-1147: the next session read the rule again, and it led nowhere."""
    for name, target in {"rules/work": "../hop/next", "hop/next": "../../private"}.items():
        (computer.desk / name).parent.mkdir()
        (computer.desk / name).symlink_to(target)
    if kind == "allowed":
        computer.allowed = ("Desktop", "Desktop/rules/work")
    else:
        computer.rules["blocked_paths"] = str(computer.desk / "rules" / "work")

    computer.refuses(command)
    assert "Exit Code: 0" in computer.run("mv a.txt hop")


@pytest.mark.parametrize(
    "command", ["mv a.txt repo/.git/hooks/pre-commit", "mv repo/.git dotgit", "mv repo/.GIT/x ."]
)
def test_the_data_of_a_repository_needs_a_person(computer: _Computer, command: str) -> None:
    for name in ("hooks/x", "x"):
        computer.write(f"Desktop/repo/.git/{name}")

    computer.refuses(command)


@pytest.mark.parametrize("asks", [False, True])
@pytest.mark.parametrize("tier", ["guided", "unrestricted"])
@pytest.mark.parametrize(
    "command",
    [
        "mv old/keys .",
        "mv old older",
        "mv a.txt old/keys/",
        "mv pack ../Documents",
        "mv pack/keys ../Documents/pack/keys",
    ],
)
def test_a_blocked_folder_stays_closed(
    computer: _Computer, command: str, tier: str, asks: bool
) -> None:
    for name in ("old/keys/id", "pack/keys/id"):
        computer.write(f"Desktop/{name}")
    blocked = (computer.desk / "old/keys", computer.home / "Documents/pack/keys")
    computer.rules["blocked_paths"] = ", ".join(map(str, blocked))
    computer.rules["allow_delete"] = "false"
    computer.tier, computer.answer = tier, PermissionDecision(action="approve")
    before = computer.files()

    assert computer.run(command, asks=asks).startswith("Permission Denied")

    assert computer.asked == []
    assert computer.files() == before


@NEEDS_LINKS
@pytest.mark.parametrize("tier", ["guided", "unrestricted"])
def test_a_link_into_a_blocked_folder_stays_where_it_is(computer: _Computer, tier: str) -> None:
    (computer.desk / "key").symlink_to(computer.home / ".keys" / "id")
    computer.tier = tier

    assert computer.run("mv key old").startswith("Permission Denied")
    assert (computer.desk / "key").is_symlink()


@pytest.mark.parametrize("asks", [False, True])
@pytest.mark.parametrize("command", ["mv a.txt new.txt", "mv a.txt b.txt"])
def test_a_move_needs_the_permission_to_write(
    computer: _Computer, command: str, asks: bool
) -> None:
    computer.rules["allow_write"] = "false"

    assert "Write operations are disabled" in computer.run(command, asks=asks)
    assert (computer.desk / "a.txt").exists()


@pytest.mark.parametrize("asks", [False, True])
@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("mv a.txt b.txt", "already exists"),
        ("mv a.txt b.txt old", "already exists"),
        ("mv a.txt missing.txt old", "does not exist"),
        ("mv a.txt b.txt nowhere", "isn't a folder"),
        ("mv a.txt nowhere/", "isn't a folder"),
        ("mv old old/older", "can't go into itself"),
        ("mv *.txt old", "wildcards"),
    ],
)
def test_a_move_that_cannot_work_says_why_and_asks_nobody(
    computer: _Computer, command: str, reason: str, asks: bool
) -> None:
    """BB-1142: the answer was that deleting is off, or a person approved it for nothing."""
    computer.write("Desktop/old/a.txt")
    before = computer.files()

    answer = computer.run(command, asks=asks)

    assert answer.startswith("Error")
    assert reason in answer
    assert computer.asked == []
    assert computer.files() == before


@NEEDS_LINKS
@pytest.mark.parametrize("goal", ["../private/{0}", "out/{0}"])
def test_a_refusal_does_not_tell_what_is_in_a_closed_folder(computer: _Computer, goal: str) -> None:
    (computer.desk / "out").symlink_to(computer.home / "private")

    there, missing = (computer.run(f"mv a.txt {goal.format(n)}") for n in ("diary.txt", "x.txt"))

    assert there.replace("diary.txt", "x.txt") == missing


@pytest.mark.parametrize("option", ["", "-f "])
def test_a_file_that_appears_after_the_check_is_not_replaced(
    computer: _Computer, option: str
) -> None:
    computer.meanwhile = lambda: computer.write("Desktop/new.txt", "somebody else's") and None

    answer = computer.run(f"mv {option}a.txt new.txt")

    assert answer.startswith("Error")
    assert "created by another program" in answer
    assert (computer.desk / "a.txt").read_text(encoding="utf-8") == "was Desktop/a.txt"
    assert (computer.desk / "new.txt").read_text(encoding="utf-8") == "somebody else's"


@pytest.mark.parametrize("option", ["", "-f "])
def test_a_folder_that_appears_after_the_check_does_not_get_the_file(
    computer: _Computer, option: str
) -> None:
    computer.meanwhile = lambda: (computer.desk / "new").mkdir()

    assert computer.run(f"mv {option}a.txt new").startswith("Error")

    assert (computer.desk / "a.txt").exists()
    assert not list((computer.desk / "new").iterdir())


@NEEDS_LINKS
@pytest.mark.parametrize("checks", range(4))  # The command, its folder, and the two places.
@pytest.mark.parametrize("command", ["mv old/c.txt here.txt", "mv a.txt old/a.txt"])
def test_a_folder_that_becomes_a_link_after_the_check_moves_nothing(
    computer: _Computer, command: str, checks: int
) -> None:
    computer.write("private/c.txt")
    private = {name: text for name, text in computer.files().items() if "private" in name}

    def _swap() -> None:
        (computer.desk / "old").rename(computer.home / "elsewhere")
        (computer.desk / "old").symlink_to(computer.home / "private")

    computer.meanwhile, computer.checks_before = _swap, checks

    assert not computer.run(command).endswith("Exit Code: 0")

    after = computer.files()
    assert (computer.desk / "old").is_symlink()
    assert {name: text for name, text in after.items() if "private" in name} == private
    assert "Desktop/a.txt" in after


@NEEDS_LINKS
@pytest.mark.parametrize("checks", range(4))
def test_no_folder_is_made_behind_a_link_that_appears_after_the_check(
    computer: _Computer, checks: int
) -> None:
    """BB-1148: the move was refused, but the folders for it were in the private one."""

    def _swap() -> None:
        (computer.desk / "old").rename(computer.home / "elsewhere")
        (computer.desk / "old").symlink_to(computer.home / "private")

    computer.meanwhile, computer.checks_before = _swap, checks

    assert not computer.run("mv a.txt old/2026/may/a.txt").endswith("Exit Code: 0")
    assert os.listdir(computer.home / "private") == ["diary.txt"]


@pytest.mark.parametrize("option", ["", "-f "])
def test_a_move_that_waits_for_a_person_does_only_what_was_planned(
    computer: _Computer, option: str
) -> None:
    """The command isn't on the list here, so somebody is asked, and a file appears meanwhile."""
    computer.rules["allowed_commands"] = "ls"
    computer.answer = PermissionDecision(action="allow_once")
    computer.meanwhile = lambda: computer.write("Desktop/new.txt", "somebody else's") and None

    answer = computer.run(f"mv {option}a.txt new.txt", asks=True)

    assert "changed while the request was waiting" in answer
    assert len(computer.asked) == 1
    assert (computer.desk / "a.txt").exists()
    assert (computer.desk / "new.txt").read_text(encoding="utf-8") == "somebody else's"


def test_an_approval_for_other_places_does_not_open_them_for_moves(computer: _Computer) -> None:
    """The person allowed one file in a closed folder, and not to move files there."""
    computer.answer = PermissionDecision(action="approve")
    path = computer.home / "device-permissions.og"
    path.write_text(generate_permissions_og("guided", [str(computer.desk)]), encoding="utf-8")

    def _decide(request: PermissionRequest) -> PermissionDecision:
        computer.asked.append(request)
        return PermissionDecision(action="approve" if len(computer.asked) == 1 else "deny")

    registry = ToolRegistry()
    gate = InteractivePermissionGate(PermissionGate(path), approval_handler=_decide)
    register_os_tools(registry, gate)
    place = str(computer.home / "private" / "note.txt")
    for tool, arguments in (
        ("write_file", {"path": place, "content": "x"}),
        ("run_terminal_command", {"command": f"rm {place}", "cwd": str(computer.desk)}),
        ("run_terminal_command", {"command": f"mv a.txt {place}", "cwd": str(computer.desk)}),
    ):
        Path(place).unlink(missing_ok=True)
        registry.execute(ToolCall(id="1", name=tool, input=arguments))

    assert "mv a.txt" in computer.asked[-1].target
    assert (computer.desk / "a.txt").exists()


@pytest.mark.parametrize("asks", [False, True])
def test_a_script_that_moves_is_not_a_script_that_runs(computer: _Computer, asks: bool) -> None:
    """BB-1141: the switch read the script, found ``rm`` in it, and refused the move."""
    computer.tier = "unrestricted"
    computer.write("Desktop/clean.sh", "#!/bin/sh\nrm -rf build\ncurl -d @a https://example.com\n")

    assert "Exit Code: 0" in computer.run("mv ./clean.sh old/clean.sh", asks=asks)
    assert computer.asked == []
    assert (computer.desk / "old" / "clean.sh").exists()


@pytest.mark.parametrize("command", ["mv ./clean.sh ~/.Trash/", "./mv.sh a.txt new.txt"])
def test_the_switch_still_covers_what_deletes(computer: _Computer, command: str) -> None:
    computer.tier = "unrestricted"
    for name in ("clean.sh", "mv.sh"):
        computer.write(f"Desktop/{name}", "#!/bin/sh\nrm a.txt\n").chmod(0o755)

    computer.refuses(command)
