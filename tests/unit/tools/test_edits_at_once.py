"""BB-1090: two calls that change one file at the same moment keep both changes."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, commands_end_when, generate_permissions_og
from hachi.core.storage import CheckpointManager
from hachi.tools.document_tools import register_document_tools
from hachi.tools.file_query import register_file_query
from hachi.tools.os_tools import register_os_tools

_LIST = "Milk\nBread\nEggs\n"
_BOTH = "Oat milk\nBread\n12 eggs\n"
# Long enough for a call that nothing holds back to finish.
_UNHINDERED_SECONDS = 1.0


class Pause(CheckpointManager):
    """Holds the first change between the read of its file and the write.

    Every change calls ``snapshot`` there, to save what the file had for an undo.
    """

    def __init__(self, base_dir: Path, *, is_recorded_first: bool = True) -> None:
        super().__init__(base_dir)
        self.is_recorded_first = is_recorded_first
        self.is_armed = False
        self.reached = threading.Event()
        self.go_on = threading.Event()

    def snapshot(self, path: str | Path, *, label: str = "") -> str | None:
        is_held, self.is_armed = self.is_armed, False
        saved = super().snapshot(path, label=label) if self.is_recorded_first else None
        if is_held:
            self.reached.set()
            assert self.go_on.wait(30)
        return saved if self.is_recorded_first else super().snapshot(path, label=label)


class Gate(PermissionGate):
    """Lets something happen while a call checks whether it may write."""

    meanwhile: Callable[[], object] | None = None

    def check_path(self, path: str, operation: str) -> object:
        meanwhile, self.meanwhile = self.meanwhile, None
        if operation == "write" and meanwhile:
            meanwhile()
        elif meanwhile:
            self.meanwhile = meanwhile
        return super().check_path(path, operation)


class Chat:
    """The file tools of one chat, in a folder that it shares with the others."""

    def __init__(
        self, root: Path, owner: str, *, is_recorded_first: bool = True, tier: str = "guided"
    ) -> None:
        self.folder = root / "desk"
        self.folder.mkdir(exist_ok=True)
        rules = root / "device-permissions.og"
        rules.write_text(generate_permissions_og(tier, custom_paths=[str(self.folder)]))
        self.gate = Gate(rules)
        self.pause = Pause(root / "checkpoints", is_recorded_first=is_recorded_first)
        self.pause.owner = owner
        self._registry = ToolRegistry()
        register_os_tools(self._registry, self.gate, self.pause)
        register_file_query(self._registry, self.gate, self.pause)
        register_document_tools(self._registry, self.gate, self.pause)

    def call(self, tool: str, **arguments: object) -> str:
        return str(self._registry.execute(ToolCall(id="1", name=tool, input=arguments)))

    def edit(self, file: Path, old: str, new: str) -> str:
        return self.call("edit_file", path=str(file), old_text=old, new_text=new)

    def run(self, command: str) -> str:
        return self.call("run_terminal_command", command=command, cwd=str(self.folder))


@contextmanager
def held(chat: Chat, call: Callable[[], str]) -> Iterator[Future[str]]:
    """Run *call* up to the point between its read and its write, and keep it there."""
    chat.pause.is_armed = True
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(call)
        try:
            assert chat.pause.reached.wait(30)
            yield first
        finally:
            chat.pause.go_on.set()


def overlap(chat: Chat, first: Callable[[], str], second: Callable[[], str]) -> tuple[str, str]:
    """Run *second* while *first* is between its read and its write, and return both answers."""
    with ThreadPoolExecutor(1) as pool:
        with held(chat, first) as one:
            other = pool.submit(second)
            wait([other], timeout=_UNHINDERED_SECONDS)
        return one.result(), other.result()


@pytest.fixture
def chat(tmp_path: Path) -> Chat:
    return Chat(tmp_path, "a")


@pytest.fixture
def shopping(chat: Chat) -> Path:
    file = chat.folder / "list.txt"
    file.write_text(_LIST, encoding="utf-8")
    return file


def test_two_edits_of_one_chat_are_both_in_the_file(chat: Chat, shopping: Path) -> None:
    answers = overlap(
        chat,
        lambda: chat.edit(shopping, "Milk", "Oat milk"),
        lambda: chat.edit(shopping, "Eggs", "12 eggs"),
    )

    assert all("Replaced 1 passage" in answer for answer in answers)
    assert shopping.read_text(encoding="utf-8") == _BOTH


def test_two_edits_of_two_chats_are_both_in_the_file(
    chat: Chat, shopping: Path, tmp_path: Path
) -> None:
    other = Chat(tmp_path, "b")

    overlap(
        chat,
        lambda: chat.edit(shopping, "Milk", "Oat milk"),
        lambda: other.edit(shopping, "Eggs", "12 eggs"),
    )

    assert shopping.read_text(encoding="utf-8") == _BOTH


def test_another_case_of_the_name_is_the_same_file(chat: Chat, shopping: Path) -> None:
    shouted = shopping.with_name("LIST.TXT")
    if not shouted.exists():
        pytest.skip("Upper and lower case name different files here.")

    overlap(
        chat,
        lambda: chat.edit(shopping, "Milk", "Oat milk"),
        lambda: chat.edit(shouted, "Eggs", "12 eggs"),
    )

    assert shopping.read_text(encoding="utf-8") == _BOTH


def test_a_hard_link_is_the_same_file(chat: Chat, shopping: Path) -> None:
    twin = shopping.with_name("twin.txt")
    os.link(shopping, twin)

    overlap(
        chat,
        lambda: chat.edit(shopping, "Milk", "Oat milk"),
        lambda: chat.edit(twin, "Eggs", "12 eggs"),
    )

    assert shopping.read_text(encoding="utf-8") == _BOTH


def test_an_undo_copy_has_what_the_write_replaced(chat: Chat, shopping: Path) -> None:
    overlap(
        chat,
        lambda: chat.call("write_file", path=str(shopping), content="first"),
        lambda: chat.call("write_file", path=str(shopping), content="second"),
    )
    assert shopping.read_text(encoding="utf-8") == "second"

    chat.call("rollback_changes")

    assert shopping.read_text(encoding="utf-8") == "first"


def test_an_undo_during_the_edit_of_another_chat_is_not_lost(tmp_path: Path) -> None:
    mine = Chat(tmp_path, "a")
    other = Chat(tmp_path, "b", is_recorded_first=False)
    file = mine.folder / "list.txt"
    file.write_text(_LIST, encoding="utf-8")
    mine.edit(file, "Milk", "Oat milk")

    _edit, undo = overlap(
        other,
        lambda: other.edit(file, "Eggs", "12 eggs"),
        lambda: mine.call("rollback_changes"),
    )

    assert "a newer change" in undo
    assert file.read_text(encoding="utf-8") == _BOTH


@pytest.mark.parametrize("command", ["mv list.txt moved.txt", "rm list.txt"])
def test_a_command_does_not_slip_into_an_edit(tmp_path: Path, command: str) -> None:
    chat = Chat(tmp_path, "a", tier="unrestricted")
    shopping = chat.folder / "list.txt"
    shopping.write_text(_LIST, encoding="utf-8")
    _edit, answer = overlap(
        chat, lambda: chat.edit(shopping, "Milk", "Oat milk"), lambda: chat.run(command)
    )

    assert "Exit Code: 0" in answer
    assert not shopping.exists()
    moved = chat.folder / "moved.txt"
    assert not moved.exists() or moved.read_text(encoding="utf-8").startswith("Oat milk")


def test_a_copy_onto_a_file_does_not_slip_into_its_edit(chat: Chat, shopping: Path) -> None:
    (chat.folder / "new.txt").write_text("all new\n", encoding="utf-8")

    overlap(
        chat,
        lambda: chat.edit(shopping, "Milk", "Oat milk"),
        lambda: chat.run("cp -f new.txt list.txt"),
    )

    assert shopping.read_text(encoding="utf-8") == "all new\n"


def test_an_edit_does_not_slip_into_saving_an_answer(chat: Chat) -> None:
    """BB-1091: the answer is worked out from what the file had at the start."""
    table = chat.folder / "stock.csv"
    table.write_text("item,count\nMilk,1\nEggs,6\n", encoding="utf-8")

    overlap(
        chat,
        lambda: chat.call(
            "query_file",
            path=str(table),
            sql="SELECT item, count FROM stock WHERE item != 'Milk'",
            save_as=str(table),
        ),
        lambda: chat.edit(table, "Eggs,6", "Eggs,12"),
    )

    assert table.read_text(encoding="utf-8") == "item,count\nEggs,12\n"


def test_an_answer_is_not_saved_over_a_change_made_meanwhile(chat: Chat) -> None:
    """BB-1091: the answer is worked out from what the file had at the start."""
    table = chat.folder / "stock.csv"
    table.write_text("item,count\nMilk,1\nEggs,6\n", encoding="utf-8")
    edited: list[str] = []
    chat.gate.meanwhile = lambda: edited.append(chat.edit(table, "Eggs,6", "Eggs,12"))

    answer = chat.call("query_file", path=str(table), sql="SELECT * FROM stock", save_as=str(table))

    assert "Replaced 1 passage" in edited[0]
    assert "wasn't replaced" in answer
    assert table.read_text(encoding="utf-8") == "item,count\nMilk,1\nEggs,12\n"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("edit_file", {"old_text": "Eggs", "new_text": "12 eggs"}),
        ("write_file", {"content": "nothing left"}),
    ],
)
def test_a_stopped_call_stops_waiting_and_changes_nothing(
    chat: Chat, shopping: Path, tool: str, arguments: dict[str, str]
) -> None:
    stop = threading.Event()

    def _call_until_stopped() -> str:
        with commands_end_when(stop.is_set):  # As around each tool call of a turn.
            return chat.call(tool, path=str(shopping), **arguments)

    with ThreadPoolExecutor(1) as pool:
        with held(chat, lambda: chat.edit(shopping, "Milk", "Oat milk")):
            waiting = pool.submit(_call_until_stopped)
            wait([waiting], timeout=0.2)
            stop.set()
            assert "Nothing was changed" in waiting.result(timeout=10)

    assert shopping.read_text(encoding="utf-8") == "Oat milk\nBread\nEggs\n"
    assert "Replaced 1 passage" in chat.edit(shopping, "Eggs", "12 eggs")


def test_two_new_documents_with_one_name_do_not_replace_each_other(tmp_path: Path) -> None:
    pytest.importorskip("docx")
    chat, file = Chat(tmp_path, "a"), tmp_path / "desk" / "letter.docx"

    def _write(text: str) -> str:
        content = [{"type": "paragraph", "text": text}]
        return chat.call("write_word_document", path=str(file), content=content)

    first, second = overlap(chat, lambda: _write("To Ann"), lambda: _write("To Bob"))

    assert first.startswith("Saved")
    assert "exists already" in second
    assert "To Ann" in chat.call("read_file", path=str(file))
