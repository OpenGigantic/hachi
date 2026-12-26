"""BB-1072: a person agrees to the undo of one change, and exactly that one is taken back."""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import (
    AskBeforePolicy,
    PermissionGate,
    ToolAccess,
    generate_permissions_og,
)
from hachi.core.storage import CheckpointManager
from hachi.tools.os_tools import register_os_tools


class Person:
    """Decides on each question, after whatever happens while the question is open."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str]] = []
        self.agrees = True
        self.meanwhile: Callable[[], object] = lambda: None

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        self.asked.append((action, summary, detail))
        self.meanwhile()
        return self.agrees, "said the test"


class Chat:
    """The file tools of one chat, in a folder that it shares with the others."""

    def __init__(self, root: Path, owner: str | None, *, asks: bool = True) -> None:
        self.folder = root / "desk"
        self.folder.mkdir(exist_ok=True)
        rules = root / "device-permissions.og"
        rules.write_text(generate_permissions_og("guided", custom_paths=[str(self.folder)]))
        self.person = Person()
        policy = AskBeforePolicy(delete_files=asks)
        self._registry = ToolRegistry(ToolAccess("guided", policy, self.person))
        checkpoints = CheckpointManager(root / "checkpoints")
        checkpoints.owner = owner
        register_os_tools(self._registry, PermissionGate(rules), checkpoints)

    def call(self, tool: str, **arguments: object) -> str:
        return str(self._registry.execute(ToolCall(id="1", name=tool, input=arguments)))

    def write(self, name: str, text: str = "x") -> Path:
        file = self.folder / name
        assert "wrote" in self.call("write_file", path=str(file), content=text)
        return file


@pytest.fixture
def chat(tmp_path: Path) -> Chat:
    return Chat(tmp_path, "a")


def test_the_question_names_the_file_and_not_the_empty_input(chat: Chat) -> None:
    file = chat.write("report.txt")

    chat.call("rollback_changes")

    [(action, summary, detail)] = chat.person.asked
    assert action == "rollback_changes"
    assert summary.startswith(f"Remove {str(file.resolve())!r}, which didn't exist before")
    assert detail.startswith("It deletes files, so it needs approval")
    assert not file.exists()


def test_a_change_that_is_gone_after_the_question_is_not_replaced_by_another(
    chat: Chat, tmp_path: Path
) -> None:
    first, second = chat.write("first.txt"), chat.write("second.txt")
    same_chat = Chat(tmp_path, "a", asks=False)
    chat.person.meanwhile = lambda: same_chat.call("rollback_changes")

    answer = chat.call("rollback_changes")

    assert "second.txt" in chat.person.asked[0][1]
    assert "Nothing was rolled back" in answer
    assert (first.exists(), second.exists()) == (True, False)


def test_an_undo_that_is_refused_changes_nothing(chat: Chat) -> None:
    file = chat.write("report.txt")
    chat.person.agrees = False

    assert chat.call("rollback_changes") == "Permission Denied: said the test"

    assert file.exists()
    chat.person.agrees = True
    chat.call("rollback_changes")
    assert not file.exists()


def test_nobody_is_asked_when_there_is_nothing_to_undo(chat: Chat, tmp_path: Path) -> None:
    theirs = Chat(tmp_path, "b").write("theirs.txt")

    assert "Nothing to roll back" in chat.call("rollback_changes")
    assert "Nothing to roll back" in chat.call("rollback_changes", path=str(theirs))

    assert chat.person.asked == []


def test_nobody_is_asked_while_the_switch_is_off(tmp_path: Path) -> None:
    chat = Chat(tmp_path, "a", asks=False)
    file = chat.write("report.txt")

    assert "Removed" in chat.call("rollback_changes")

    assert chat.person.asked == []
    assert not file.exists()


def test_the_question_says_when_the_chat_of_a_change_is_not_known(
    chat: Chat, tmp_path: Path
) -> None:
    old = Chat(tmp_path, None).write("old.txt")

    assert "name its file" in chat.call("rollback_changes")
    assert chat.person.asked == []

    chat.call("rollback_changes", path=str(old))
    [(_action, summary, _detail)] = chat.person.asked
    assert "It isn't known which chat made that change." in summary
    assert not old.exists()


def _lose_copies(root: Path) -> None:
    for copy in (root / "checkpoints" / "snapshots").iterdir():
        copy.unlink()


def test_nobody_is_asked_about_an_undo_whose_saved_copy_is_gone(chat: Chat, tmp_path: Path) -> None:
    """BB-1073: the answer was "Restored previous version", and the file still had the new text."""
    file = chat.write("report.txt", "old")
    chat.write("report.txt", "new")
    _lose_copies(tmp_path)

    answer = chat.call("rollback_changes")

    assert "saved copy" in answer
    assert "the file was left as it is" in answer
    assert chat.person.asked == []
    assert file.read_text(encoding="utf-8") == "new"


def test_a_copy_that_goes_while_the_person_decides_is_not_called_restored(
    chat: Chat, tmp_path: Path
) -> None:
    file = chat.write("report.txt", "old")
    chat.write("report.txt", "new")
    chat.person.meanwhile = lambda: _lose_copies(tmp_path)

    answer = chat.call("rollback_changes")

    assert len(chat.person.asked) == 1
    assert "the file was left as it is" in answer
    assert file.read_text(encoding="utf-8") == "new"


def test_an_undo_that_stops_halfway_says_so_and_can_be_repeated(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1073: the answer had only the error, not that the file was incomplete."""
    file = chat.write("report.txt", "the old text")
    chat.write("report.txt", "new")

    def fill_the_disk(path: Path, data: bytes) -> int:
        with path.open("wb") as half:
            half.write(data[:3])
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with monkeypatch.context() as disk:
        disk.setattr(Path, "write_bytes", fill_the_disk)
        answer = chat.call("rollback_changes")

    assert os.strerror(errno.ENOSPC) in answer
    assert f"'{file.resolve()}' may be incomplete" in answer
    assert "can be repeated" in answer
    assert "Restored" in chat.call("rollback_changes")
    assert file.read_text(encoding="utf-8") == "the old text"


def test_an_undo_leaves_another_file_that_has_the_name_now(chat: Chat) -> None:
    """BB-1088: the undo of a new file deleted whatever was at its path by then."""
    notes = chat.write("notes.txt")
    thesis = chat.folder / "thesis.txt"
    thesis.write_text("three years of work", encoding="utf-8")
    notes.rename(chat.folder / "old.txt")
    thesis.rename(notes)

    answer = chat.call("rollback_changes")

    assert "has changed since then" in answer
    assert chat.person.asked == []
    assert notes.read_text(encoding="utf-8") == "three years of work"


def test_an_undo_keeps_what_a_person_added_after_the_change(chat: Chat) -> None:
    file = chat.write("report.txt", "old")
    chat.write("report.txt", "new")
    file.write_text("new, and an hour of my own work", encoding="utf-8")

    answer = chat.call("rollback_changes")

    assert "has changed since then" in answer
    assert file.read_text(encoding="utf-8") == "new, and an hour of my own work"


def test_an_undo_keeps_what_a_person_adds_while_the_question_is_open(chat: Chat) -> None:
    file = chat.write("report.txt", "old")
    chat.write("report.txt", "new")
    chat.person.meanwhile = lambda: file.write_text("my own", encoding="utf-8")

    assert "has changed since then" in chat.call("rollback_changes")

    assert file.read_text(encoding="utf-8") == "my own"


def test_a_change_of_another_file_can_be_undone_by_its_name(chat: Chat) -> None:
    first = chat.write("first.txt")
    chat.write("second.txt").write_text("my own", encoding="utf-8")

    assert "name that file" in chat.call("rollback_changes")
    assert "Removed" in chat.call("rollback_changes", path=str(first))

    assert not first.exists()


def test_an_undo_does_not_say_that_it_removed_a_file_that_was_gone(chat: Chat) -> None:
    file = chat.write("notes.txt")
    file.rename(chat.folder / "old.txt")

    answer = chat.call("rollback_changes")

    assert "isn't there any more" in answer
    assert (chat.folder / "old.txt").exists()


def test_an_undo_brings_back_a_file_that_was_deleted_after_the_change(chat: Chat) -> None:
    file = chat.write("report.txt", "old")
    chat.write("report.txt", "new")
    file.unlink()

    assert "Restored" in chat.call("rollback_changes")

    assert file.read_text(encoding="utf-8") == "old"


def test_several_changes_of_one_file_are_undone_one_after_the_other(chat: Chat) -> None:
    file = chat.write("report.txt", "one")
    chat.write("report.txt", "two")
    chat.call("edit_file", path=str(file), old_text="two", new_text="three")

    seen = []
    while "Restored" in chat.call("rollback_changes"):
        seen.append(file.read_text(encoding="utf-8"))

    assert seen == ["two", "one"]
    assert not file.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows may refuse to create a link")
def test_an_undo_does_not_follow_a_link_that_took_the_place_of_a_folder(
    chat: Chat, tmp_path: Path
) -> None:
    """BB-1088: the old text went to whatever place the path led to by then."""
    (chat.folder / "drafts").mkdir()
    chat.write("drafts/report.txt", "old")
    chat.write("drafts/report.txt", "new")
    elsewhere = tmp_path / "elsewhere"
    (chat.folder / "drafts").rename(elsewhere)
    (chat.folder / "drafts").symlink_to(elsewhere)

    answer = chat.call("rollback_changes")

    assert "leads to another place now" in answer
    assert chat.person.asked == []
    assert (elsewhere / "report.txt").read_text(encoding="utf-8") == "new"
