"""New Word and Excel files get the checks of ``write_file``, and never replace one silently."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from hachi.client import Approval
from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import (
    InteractivePermissionGate,
    PermissionDecision,
    PermissionGate,
    PermissionRequest,
    generate_permissions_og,
)
from hachi.core.storage import CheckpointManager
from hachi.tools.document_tools import register_document_tools
from hachi.tools.os_tools import register_os_tools

pytest.importorskip("docx")
pytest.importorskip("openpyxl")

_CONTENT = {
    "docx": ("write_word_document", {"content": [{"type": "paragraph", "text": "New words"}]}),
    "xlsx": ("write_excel_workbook", {"sheets": [{"name": "New words", "rows": [["a"]]}]}),
}
_OLD = b"PK\3\4 made by somebody else"
NEEDS_MODES = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="Modes don't close a file here."
)


class _Desk:
    """A folder that Hachi may use, one that it may not, and a person who can be asked."""

    def __init__(self, root: Path, tier: str = "guided", *, answers: str = "") -> None:
        self.open, self.closed = root / "open", root / "closed"
        self.open.mkdir()
        self.closed.mkdir()
        self.asked: list[PermissionRequest] = []
        self._answer = answers
        rules = root / "permissions.og"
        rules.write_text(generate_permissions_og(tier, custom_paths=[str(self.open)]), "utf-8")
        base = PermissionGate(rules)
        gate = InteractivePermissionGate(base, self._decide) if answers else base
        checkpoints = CheckpointManager(root / "checkpoints")
        self._registry = ToolRegistry()
        register_os_tools(self._registry, gate, checkpoints)
        register_document_tools(self._registry, gate, checkpoints)

    def _decide(self, request: PermissionRequest) -> PermissionDecision:
        self.asked.append(request)
        return PermissionDecision("deny" if self._answer == "deny" else "allow_once")

    def write(self, file: Path | str, kind: str, **more: object) -> str:
        tool, content = _CONTENT[kind]
        return self.call(tool, path=str(file), **content, **more)

    def call(self, tool: str, **arguments: object) -> str:
        return str(self._registry.execute(ToolCall(id="1", name=tool, input=arguments)))

    def old(self, kind: str) -> Path:
        file = self.open / f"old.{kind}"
        file.write_bytes(_OLD)
        return file


@pytest.fixture(params=["docx", "xlsx"])
def kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def test_a_new_file_gets_the_folders_that_it_needs_and_can_be_undone(
    tmp_path: Path, kind: str
) -> None:
    desk = _Desk(tmp_path)
    file = desk.open / "2026" / f"new.{kind}"

    answer = desk.write(file, kind)

    assert "New words" in desk.call("read_file", path=str(file))
    assert f"'{file}'" in answer
    assert "Removed" in desk.call("rollback_changes")
    assert not file.exists()


def test_an_undo_keeps_what_a_person_changed_in_the_document(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path)
    file = desk.open / f"new.{kind}"
    desk.write(file, kind)
    file.write_bytes(_OLD)

    assert "has changed since then" in desk.call("rollback_changes")

    assert file.read_bytes() == _OLD


def test_a_file_that_exists_is_not_replaced(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, answers="approve")
    file = desk.old(kind)

    answer = desk.write(file, kind)

    assert answer.startswith("Error")
    assert "can't change" in answer
    assert "another name" in answer
    assert file.read_bytes() == _OLD
    assert desk.asked == []
    assert "Nothing to roll back" in desk.call("rollback_changes")


def test_a_person_is_asked_before_a_file_is_replaced_and_can_undo_it(
    tmp_path: Path, kind: str
) -> None:
    desk = _Desk(tmp_path, answers="approve")
    file = desk.old(kind)

    answer = desk.write(file, kind, replace=True)

    [request] = desk.asked
    assert str(file) in request.target
    shown = {"operation": request.operation, "tool": request.tool, "target": request.target}
    assert Approval.from_api(shown).risk == "high"
    assert "New words" in desk.call("read_file", path=str(file))
    assert "rollback_changes" in answer
    assert "Restored" in desk.call("rollback_changes")
    assert file.read_bytes() == _OLD


def test_a_person_can_keep_the_old_file(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, answers="deny")
    file = desk.old(kind)

    answer = desk.write(file, kind, replace=True)

    assert answer.startswith("Permission Denied")
    assert file.read_bytes() == _OLD
    assert "Nothing to roll back" in desk.call("rollback_changes")


def test_nothing_is_replaced_when_nobody_can_be_asked(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path)
    file = desk.old(kind)

    answer = desk.write(file, kind, replace=True)

    assert "needs human approval" in answer
    assert "another name" in answer
    assert file.read_bytes() == _OLD


def test_the_unrestricted_tier_replaces_a_file_without_a_question(
    tmp_path: Path, kind: str
) -> None:
    desk = _Desk(tmp_path, "unrestricted")
    file = desk.old(kind)

    desk.write(file, kind, replace=True)

    assert file.read_bytes() != _OLD
    assert "Restored" in desk.call("rollback_changes")


def test_replace_needs_no_file_that_is_there(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, answers="deny")

    desk.write(desk.open / f"new.{kind}", kind, replace=True)

    assert (desk.open / f"new.{kind}").exists()


def test_a_folder_outside_needs_the_same_approval_as_for_a_text(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, answers="approve")

    desk.call("write_file", path=str(desk.closed / "a.txt"), content="x")
    desk.write(desk.closed / f"a.{kind}", kind)

    text, document = desk.asked
    assert (text.operation, text.tool) == (document.operation, document.tool)
    assert document.target == str(desk.closed / f"a.{kind}")
    assert (desk.closed / f"a.{kind}").exists()


@pytest.mark.parametrize("tier", ["sandbox", "guided"])
def test_a_folder_outside_stays_as_it_is_without_a_person(
    tmp_path: Path, kind: str, tier: str
) -> None:
    desk = _Desk(tmp_path, tier)

    answer = desk.write(desk.closed / f"a.{kind}", kind)

    assert answer.startswith("Permission Denied")
    assert list(desk.closed.iterdir()) == []


def test_a_blocked_folder_stays_closed_whatever_a_person_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    desk = _Desk(tmp_path, answers="approve")
    keys = Path.home() / ".ssh"
    keys.mkdir(parents=True, exist_ok=True)

    answer = desk.write(keys / f"a.{kind}", kind, replace=True)

    assert "blocked" in answer
    assert desk.asked == []
    assert not (keys / f"a.{kind}").exists()


@pytest.mark.skipif(os.name == "nt", reason="a link needs a right on Windows")
def test_a_link_counts_as_the_place_that_it_leads_to(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path)
    outside, inside = desk.open / f"outside.{kind}", desk.open / f"inside.{kind}"
    outside.symlink_to(desk.closed / f"a.{kind}")
    inside.symlink_to(desk.open / f"real.{kind}")

    assert desk.write(outside, kind).startswith("Permission Denied")
    desk.write(inside, kind)

    assert list(desk.closed.iterdir()) == []
    assert inside.is_symlink()
    assert (desk.open / f"real.{kind}").is_file()


@pytest.mark.skipif(os.name == "nt", reason="a link needs a right on Windows")
def test_a_link_to_a_text_does_not_make_the_text_a_document(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, "unrestricted")
    text = desk.open / "notes.txt"
    text.write_text("notes", "utf-8")
    link = desk.open / f"a.{kind}"
    link.symlink_to(text)

    answer = desk.write(link, kind, replace=True)

    assert answer.startswith("Error")
    assert text.read_text("utf-8") == "notes"


@pytest.mark.parametrize("name", ["new", "new.txt", "new.{other}", "new.{kind}m", "new.{kind}.csv"])
def test_a_wrong_ending_is_refused(tmp_path: Path, kind: str, name: str) -> None:
    desk = _Desk(tmp_path)
    other = "xlsx" if kind == "docx" else "docx"
    name = name.format(kind=kind, other=other)

    answer = desk.write(desk.open / name, kind)

    assert answer.startswith("Error")
    assert f".{kind}" in answer
    assert list(desk.open.iterdir()) == []


def test_an_ending_in_capitals_is_the_same_ending(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path)

    desk.write(desk.open / f"NEW.{kind.upper()}", kind)

    assert (desk.open / f"NEW.{kind.upper()}").is_file()


def test_a_folder_with_such_a_name_is_left_alone(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, "unrestricted")
    folder = desk.open / f"a.{kind}"
    folder.mkdir()

    answer = desk.write(folder, kind, replace=True)

    assert "not a regular file" in answer
    assert folder.is_dir()


def test_a_file_over_the_size_limit_is_not_written(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path)
    rules = tmp_path / "permissions.og"
    text = rules.read_text("utf-8").splitlines()
    limited = ["max_file_size_mb=0" if "max_file_size_mb" in line else line for line in text]
    rules.write_text("\n".join(limited), "utf-8")
    registry = ToolRegistry()
    register_document_tools(registry, PermissionGate(rules), None)
    tool, content = _CONTENT[kind]
    arguments = {"path": str(desk.open / f"a.{kind}"), **content}

    answer = str(registry.execute(ToolCall(id="1", name=tool, input=arguments)))

    assert "max_file_size_mb" in answer
    assert list(desk.open.iterdir()) == []


@NEEDS_MODES
def test_a_failed_write_leaves_the_old_file_and_nothing_else(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, "unrestricted")
    file = desk.old(kind)
    desk.open.chmod(0o500)
    try:
        replaced = desk.write(file, kind, replace=True)
        new = desk.write(desk.open / f"new.{kind}", kind)
    finally:
        desk.open.chmod(0o700)

    assert replaced.startswith("Error")
    assert new.startswith("Error")
    assert file.read_bytes() == _OLD
    assert [each.name for each in desk.open.iterdir()] == [file.name]


@NEEDS_MODES
def test_a_write_protected_file_is_not_replaced(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, "unrestricted")
    file = desk.old(kind)
    file.chmod(0o400)

    answer = desk.write(file, kind, replace=True)

    assert answer.startswith("Error")
    assert file.read_bytes() == _OLD


@NEEDS_MODES
def test_a_document_can_be_read_by_the_same_people_as_a_text(tmp_path: Path, kind: str) -> None:
    desk = _Desk(tmp_path, "unrestricted")
    text, new, old = desk.open / "a.txt", desk.open / f"a.{kind}", desk.old(kind)
    old.chmod(0o640)

    desk.call("write_file", path=str(text), content="x")
    desk.write(new, kind)
    desk.write(old, kind, replace=True)

    assert stat.S_IMODE(new.stat().st_mode) == stat.S_IMODE(text.stat().st_mode)
    assert stat.S_IMODE(old.stat().st_mode) == 0o640
