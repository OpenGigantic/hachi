"""A move to another disk copies first, and then removes only what it has copied."""

from __future__ import annotations

import errno
import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools.os_tools import register_os_tools

NEEDS_LINKS = pytest.mark.skipif(os.name == "nt", reason="Windows needs a right to make links.")
NEEDS_MODES = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="Modes don't close a folder here."
)
_TRIP = {"one.txt": "first", "sub/two.txt": "second"}


class _Computer:
    """A desktop, and a disk at ``usb`` where another program can act before a copy is done.

    Only the test for another disk is fake: a rename to another folder fails, as between two
    disks. ``meanwhile`` runs once, when the copy is complete and the source is still there.
    """

    def __init__(self, home: Path, tier: str) -> None:
        self.home, self.tier = home, tier
        self.desk, self.usb = home / "Desktop", home / "usb"
        self.trip = self.desk / "trip"
        self.meanwhile: Callable[[], object] = lambda: None
        self.usb.mkdir()
        self.write(self.desk / "a.txt", "a")
        for name, text in _TRIP.items():
            self.write(self.trip / name, text)

    def write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run(self, command: str) -> str:
        """Run a command on the desktop, where nobody can be asked."""
        folders = None if self.tier == "unrestricted" else [str(self.desk), str(self.usb)]
        text = generate_permissions_og(self.tier, custom_paths=folders)
        rules = self.home / "device-permissions.og"
        rules.write_text(re.sub(r"(?m)^blocked_paths=.*$", "blocked_paths=", text), "utf-8")
        registry = ToolRegistry()
        register_os_tools(registry, PermissionGate(rules))
        arguments = {"command": command, "cwd": str(self.desk)}
        return str(registry.execute(ToolCall(id="1", name="run_terminal_command", input=arguments)))


def _texts(folder: Path) -> dict[str, str]:
    """Return the text of each file in *folder*, by its path from there."""
    return {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


@pytest.fixture(params=["guided", "unrestricted"])
def computer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> _Computer:
    computer = _Computer(tmp_path.resolve(), request.param)
    replace = Path.replace

    def _replace(source: Path, target: Path) -> Path:
        if source.parent != Path(target).parent:
            raise OSError(errno.EXDEV, "Cross-device link")
        moved = replace(source, target)
        computer.meanwhile()
        return moved

    monkeypatch.setattr(Path, "replace", _replace)
    return computer


@NEEDS_LINKS
def test_a_folder_moves_with_everything_in_it(computer: _Computer) -> None:
    trip = computer.trip
    (trip / "empty").mkdir()
    (trip / "again.txt").hardlink_to(trip / "one.txt")
    (trip / "link").symlink_to("sub")
    (trip / "sub" / "gone").symlink_to("nowhere")

    assert "Exit Code: 0" in computer.run("mv trip ../usb")

    assert not trip.exists()
    moved = computer.usb / "trip"
    assert _texts(moved) == {**_TRIP, "again.txt": "first"}
    assert (moved / "empty").is_dir()
    assert os.readlink(moved / "link") == "sub"
    assert os.readlink(moved / "sub" / "gone") == "nowhere"


def test_what_arrives_during_the_copy_stays(computer: _Computer) -> None:
    """BB-1144: a file that was saved into the folder meanwhile was deleted with it."""
    late = {"film.mp4": "a film", "sub/notes.txt": "notes", "new/deep/x.txt": "x"}

    def _save() -> None:
        for name, text in late.items():
            computer.write(computer.trip / name, text)

    computer.meanwhile = _save

    answer = computer.run("mv trip ../usb")

    assert _texts(computer.trip) == late
    assert _texts(computer.usb / "trip") == _TRIP
    assert answer.startswith("Error")
    assert "complete copy" not in answer
    assert all(f"'{name}'" in answer for name in late)
    assert not any(f"'{name}'" in answer for name in _TRIP)


@NEEDS_LINKS
@pytest.mark.parametrize("has_other_name", [False, True])
@pytest.mark.parametrize("has_old_time", [False, True])
@pytest.mark.parametrize("text", ["newer text", "other"])  # The second is as long as the first.
def test_a_file_that_changes_during_the_copy_keeps_its_text(
    computer: _Computer, text: str, *, has_old_time: bool, has_other_name: bool
) -> None:
    """BB-1144: the new text was deleted with the file, and the copy had the old one."""
    file = computer.trip / "one.txt"
    if has_other_name:
        (computer.desk / "same.txt").hardlink_to(file)
    before = file.stat()

    def _save() -> None:
        file.write_text(text, encoding="utf-8")
        if has_old_time:
            os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))

    computer.meanwhile = _save

    answer = computer.run("mv trip ../usb")

    assert _texts(computer.trip) == {"one.txt": text}
    assert _texts(computer.usb / "trip") == _TRIP
    assert answer.startswith("Error")
    assert "'one.txt'" in answer


def test_a_single_file_that_changes_during_the_copy_stays(computer: _Computer) -> None:
    file = computer.desk / "a.txt"
    computer.meanwhile = lambda: file.write_text("b", encoding="utf-8")

    answer = computer.run("mv a.txt ../usb")

    assert file.read_text(encoding="utf-8") == "b"
    assert answer.startswith("Error")
    assert f"'{file}'" in answer
    assert f"'{computer.usb / 'a.txt'}'" in answer


def test_a_new_folder_that_took_the_name_stays(computer: _Computer) -> None:
    kept = computer.home / "kept"

    def _swap() -> None:
        computer.trip.rename(kept)
        computer.write(computer.trip / "other.txt", "something else")

    computer.meanwhile = _swap

    assert computer.run("mv trip ../usb").startswith("Error")

    assert _texts(kept) == _TRIP
    assert _texts(computer.trip) == {"other.txt": "something else"}


@NEEDS_LINKS
@pytest.mark.parametrize("name", [".", "sub"])
def test_nothing_is_removed_through_a_link_that_took_the_name(
    computer: _Computer, name: str
) -> None:
    folder, kept = computer.trip / name, computer.home / "kept"

    def _swap() -> None:
        folder.rename(kept)
        folder.symlink_to(kept)

    computer.meanwhile = _swap

    assert computer.run("mv trip ../usb").startswith("Error")

    assert (kept / "two.txt").exists() or _texts(kept) == _TRIP
    assert folder.is_symlink()


def test_a_folder_that_went_away_during_the_copy_is_no_success(computer: _Computer) -> None:
    computer.meanwhile = lambda: computer.trip.rename(computer.desk / "holiday")

    answer = computer.run("mv trip ../usb")

    assert answer.startswith("Error")
    assert "complete copy" in answer
    assert _texts(computer.desk / "holiday") == _TRIP


@NEEDS_MODES
def test_a_closed_folder_stays_with_what_is_in_it(computer: _Computer) -> None:
    """The copy is complete, but nothing in a read-only folder can be removed."""
    closed = computer.trip / "sub"
    closed.chmod(0o555)
    try:
        answer = computer.run("mv trip ../usb")
    finally:
        closed.chmod(0o755)
        (computer.usb / "trip" / "sub").chmod(0o755)

    assert answer.startswith("Error")
    assert "complete copy" in answer
    assert "Permission denied" in answer
    assert (closed / "two.txt").exists()
    assert _texts(computer.usb / "trip") == _TRIP
