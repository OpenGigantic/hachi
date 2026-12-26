"""BB-1072: a person agrees to the undo of one change, and exactly that one is taken back."""

from __future__ import annotations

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
