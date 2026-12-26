"""Which change an undo takes back, and that no entry is lost when chats write together."""

from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from hachi.core.storage import CheckpointManager, NoChangeError

_ENTRIES = 60
_SNAPSHOTS = """
import sys
from pathlib import Path
from hachi.core.storage import CheckpointManager
manager = CheckpointManager(Path(sys.argv[1]))
print("ready", flush=True)
sys.stdin.readline()
for number in range(int(sys.argv[2])):
    manager.snapshot(Path(sys.argv[1]) / f"{sys.argv[3]}-{number}.txt")
"""

OpenChat = Callable[[str | None], CheckpointManager]


@pytest.fixture
def open_chat(tmp_path: Path) -> OpenChat:
    """Return a function that opens the undo list as the chat with a saved id does."""

    def _open(owner: str | None) -> CheckpointManager:
        manager = CheckpointManager(tmp_path / "checkpoints")
        manager.owner = owner
        return manager

    return _open


def _write(chat: CheckpointManager, file: Path, text: str) -> None:
    chat.snapshot(file)
    file.write_text(text, encoding="utf-8")


def test_an_undo_takes_back_the_newest_change_of_its_own_chat(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    """BB-1070: it took back the newest change of all chats."""
    mine, theirs = tmp_path / "mine.txt", tmp_path / "theirs.txt"
    _write(open_chat("a"), mine, "mine")
    _write(open_chat("b"), theirs, "theirs")

    assert open_chat("a").rollback() == {"status": "removed", "path": str(mine.resolve())}
    assert open_chat("a").rollback()["status"] == "no_checkpoint"
    assert theirs.exists()


def test_a_file_of_another_chat_is_left_alone_although_it_is_named(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    theirs = tmp_path / "theirs.txt"
    _write(open_chat("b"), theirs, "theirs")

    with pytest.raises(NoChangeError, match="another chat changed"):
        open_chat("a").find_change(theirs)
    assert open_chat("a").rollback(theirs)["status"] == "no_checkpoint"
    assert theirs.exists()


def test_a_change_without_a_chat_is_taken_back_only_if_its_file_is_named(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    """Entries from version 0.4.1 and before don't say which chat made them."""
    old = tmp_path / "old.txt"
    _write(open_chat(None), old, "from an older version")

    with pytest.raises(NoChangeError, match="name its file"):
        open_chat("a").find_change()
    assert old.exists()

    change = open_chat("a").find_change(old)
    assert not change.has_known_chat
    open_chat("a").take_back(change)
    assert not old.exists()


@pytest.mark.parametrize("newer", ["b", None])
def test_an_undo_does_not_take_back_a_newer_change_of_the_same_file(
    open_chat: OpenChat, tmp_path: Path, newer: str | None
) -> None:
    file = tmp_path / "shared.txt"
    file.write_text("0", encoding="utf-8")
    _write(open_chat("a"), file, "1")
    _write(open_chat(newer), file, "2")

    with pytest.raises(NoChangeError, match="newer change"):
        open_chat("a").find_change()
    assert file.read_text(encoding="utf-8") == "2"

    open_chat(newer).rollback()
    open_chat("a").rollback()
    assert file.read_text(encoding="utf-8") == "0"


def test_nothing_is_taken_back_instead_of_a_change_that_is_gone(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    chat = open_chat("a")
    _write(chat, first, "1")
    _write(chat, second, "2")
    shown = chat.find_change()
    chat.take_back(shown)

    with pytest.raises(NoChangeError, match="Nothing was rolled back"):
        chat.take_back(shown)
    assert (first.exists(), second.exists()) == (True, False)


def test_nothing_is_taken_back_after_the_file_changed_again(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    file = tmp_path / "report.txt"
    chat = open_chat("a")
    _write(chat, file, "1")
    shown = chat.find_change()
    _write(chat, file, "2")

    with pytest.raises(NoChangeError, match="newer change"):
        chat.take_back(shown)
    assert file.read_text(encoding="utf-8") == "2"


def _lose_copies(root: Path) -> None:
    for copy in (root / "checkpoints" / "snapshots").iterdir():
        copy.unlink()


def test_an_undo_without_its_saved_copy_leaves_the_file_as_it_is(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    """BB-1073: it said that the file was restored."""
    file = tmp_path / "report.txt"
    file.write_text("old", encoding="utf-8")
    _write(open_chat("a"), file, "new")
    _lose_copies(tmp_path)

    with pytest.raises(NoChangeError, match="saved copy .* is gone"):
        open_chat("a").find_change()
    assert open_chat("a").rollback()["status"] == "no_checkpoint"
    assert file.read_text(encoding="utf-8") == "new"


def test_a_copy_that_goes_after_the_change_was_found_is_missed_too(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    file = tmp_path / "report.txt"
    file.write_text("old", encoding="utf-8")
    chat = open_chat("a")
    _write(chat, file, "new")
    shown = chat.find_change()
    _lose_copies(tmp_path)

    for _attempt in range(2):  # Two undos can wait for an answer about the same change.
        with pytest.raises(NoChangeError, match="saved copy .* is gone"):
            chat.take_back(shown)
    assert file.read_text(encoding="utf-8") == "new"


def test_a_change_without_its_copy_does_not_block_the_older_ones(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    file, other = tmp_path / "report.txt", tmp_path / "other.txt"
    chat = open_chat("a")
    _write(chat, other, "other")
    _write(chat, file, "1")
    _write(chat, file, "2")
    _lose_copies(tmp_path)

    assert chat.rollback()["status"] == "no_checkpoint"
    assert chat.rollback() == {"status": "removed", "path": str(file.resolve())}
    assert chat.rollback() == {"status": "removed", "path": str(other.resolve())}
    with pytest.raises(NoChangeError, match="this chat has no change of"):
        chat.find_change(file)


def test_a_change_without_its_copy_is_still_safe_from_other_chats(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    file = tmp_path / "shared.txt"
    _write(open_chat("a"), file, "1")
    _write(open_chat("b"), file, "2")
    _lose_copies(tmp_path)
    assert open_chat("b").rollback()["status"] == "no_checkpoint"

    with pytest.raises(NoChangeError, match="newer change"):
        open_chat("a").find_change()
    assert file.read_text(encoding="utf-8") == "2"


def test_chats_that_write_together_lose_no_entry(open_chat: OpenChat, tmp_path: Path) -> None:
    """BB-1071: snapshots failed, and entries were missing afterwards."""
    failures: list[Exception] = []
    start = threading.Barrier(3)

    def _work(name: str) -> None:
        chat = open_chat(name)
        start.wait()
        try:
            for number in range(_ENTRIES):
                chat.snapshot(tmp_path / f"{name}-{number}.txt")
                chat.prune_old_snapshots()
        except Exception as exc:  # noqa: BLE001 - a thread's exception fails no test by itself
            failures.append(exc)

    chats = [threading.Thread(target=_work, args=(name,)) for name in "abc"]
    for chat in chats:
        chat.start()
    for chat in chats:
        chat.join()

    assert failures == []
    assert open_chat(None).count() == 3 * _ENTRIES


def test_processes_that_write_together_lose_no_entry(open_chat: OpenChat, tmp_path: Path) -> None:
    """BB-1071: the lock was one of each chat, so nothing kept two processes apart."""
    command = [sys.executable, "-c", _SNAPSHOTS, str(tmp_path / "checkpoints"), str(_ENTRIES)]
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    processes = [subprocess.Popen([*command, name], text=True, **pipes) for name in "ab"]
    for process in processes:
        assert process.stdout is not None
        assert process.stdout.readline() == "ready\n"

    errors = []
    for process in processes:
        assert process.stdin is not None
        process.stdin.write("go\n")
        process.stdin.flush()
    for process in processes:
        errors.append(process.communicate(timeout=60)[1])

    assert errors == ["", ""]
    assert open_chat(None).count() == 2 * _ENTRIES
