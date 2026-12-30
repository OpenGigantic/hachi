"""Reading a file that the user attached needs no approval, in every permission tier."""

from __future__ import annotations

import json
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
from hachi.tools.file_tools import register_file_tools


class _Session:
    """The attachment tools of a session whose user refuses every request."""

    def __init__(self, tier: str, rules: Path) -> None:
        rules.write_text(generate_permissions_og(tier), "utf-8")
        self.asked: list[object] = []
        self._registry = ToolRegistry()
        register_file_tools(
            self._registry, InteractivePermissionGate(PermissionGate(rules), self._refuse)
        )

    def _refuse(self, request: object) -> PermissionDecision:
        self.asked.append(request)
        return PermissionDecision(action="deny")

    def call(self, tool: str, **tool_input: object) -> str:
        return str(self._registry.execute(ToolCall(id="1", name=tool, input=tool_input)))


def _attach(folder: Path) -> str:
    """Attach a file as a session that may read *folder*, and return its id."""
    notes = folder / "notes.txt"
    notes.write_text("The parcel is in room 114.", "utf-8")
    rules = folder / "attach.og"
    rules.write_text(generate_permissions_og("guided", custom_paths=[str(folder)]), "utf-8")
    registry = ToolRegistry()
    register_file_tools(
        registry,
        InteractivePermissionGate(
            PermissionGate(rules), lambda _request: PermissionDecision(action="approve")
        ),
    )
    call = ToolCall(id="1", name="attach_file", input={"path": str(notes)})
    return str(json.loads(str(registry.execute(call)))["file_id"])


@pytest.mark.parametrize("tier", ["sandbox", "guided", "unrestricted"])
def test_an_attached_file_is_read_without_a_question(
    tmp_path: Path, isolated_hachi_home: Path, tier: str
) -> None:
    file_id = _attach(tmp_path)
    session = _Session(tier, tmp_path / "rules.og")

    assert "room 114" in session.call("read_attachment", file_id=file_id)
    assert "notes.txt" in session.call("list_attachments")
    assert session.asked == []


def test_an_id_is_never_a_way_to_another_file(tmp_path: Path, isolated_hachi_home: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("the code is 9321", "utf-8")
    session = _Session("sandbox", tmp_path / "rules.og")

    for file_id in (str(secret), "../secret.txt", "secret.txt", "..\\secret.txt"):
        assert "9321" not in session.call("read_attachment", file_id=file_id)


def test_attaching_a_file_still_needs_permission(tmp_path: Path, isolated_hachi_home: Path) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("private", "utf-8")
    session = _Session("sandbox", tmp_path / "rules.og")

    assert "Permission denied" in session.call("attach_file", path=str(notes))
    assert json.loads(session.call("list_attachments")) == []
