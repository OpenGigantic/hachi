"""What a model reads when a loop or a script that changes files is refused."""

from __future__ import annotations

from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An allowed folder with two files, in a home of its own."""
    desk = tmp_path / "Desktop"
    desk.mkdir()
    for name in ("a.txt", "b.txt"):
        (desk / name).write_text(name, encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return desk


def _run(desk: Path, command: str, *, can_ask: bool = True, can_delete: bool = True) -> str:
    def _approve(_request: object) -> PermissionDecision:
        return PermissionDecision(action="approve")

    rules = desk.parent / "device-permissions.og"
    text = generate_permissions_og("guided", custom_paths=[str(desk)])
    if can_delete:
        text = text.replace("allow_delete=false", "allow_delete=true")
    rules.write_text(text, encoding="utf-8")
    gate = PermissionGate(rules)
    registry = ToolRegistry()
    asking = InteractivePermissionGate(gate, approval_handler=_approve)
    register_os_tools(registry, asking if can_ask else gate)
    arguments = {"command": command, "cwd": str(desk)}
    return str(registry.execute(ToolCall(id="1", name="run_terminal_command", input=arguments)))


@pytest.mark.parametrize(
    "command",
    [
        'n=1; for f in $(ls | sort); do mv "$f" "trip_$n.txt"; n=$((n+1)); done',
        "for f in *.txt; do cp $f $f.bak; done",
        "ls *.txt | xargs -I{} mv {} old/{}",
        "find . -name '*.txt' -exec rm {} \\; && ls",
        "cd . && python3 -c \"import os; os.rename('a.txt', 'z.txt')\"",
        "cd . && python3 -c \"import shutil; shutil.move('a.txt', 'z.txt')\"",
        "cd . && python3 -c \"from pathlib import Path; Path('a.txt').rename('z.txt')\"",
    ],
)
def test_a_refused_loop_over_files_names_the_command_for_one(desk: Path, command: str) -> None:
    """BB-893: a model went on with a script of its own, which lost three of four photos."""
    answer = _run(desk, command)

    assert "Shell operators are not allowed" in answer
    assert "call run_terminal_command once for each file, such as mv a.jpg b.jpg" in answer
    assert "query_file" not in answer
    assert _run(desk, "mv a.txt b.txt").startswith("Error")  # It never replaces another file.


@pytest.mark.parametrize("can_delete", [True, False])
def test_the_command_for_one_file_can_need_approval_where_nobody_can_be_asked(
    desk: Path, *, can_delete: bool
) -> None:
    """In ``hachi run``, ``mv`` is refused like the script, unless the user allows deleting."""
    script = "python3 -c \"import os; os.rename('a.txt', 'z.txt')\""

    refused = _run(desk, script, can_ask=False, can_delete=can_delete)
    moved = _run(desk, "mv a.txt z.txt", can_ask=False, can_delete=can_delete)

    assert "once for each file, such as mv a.jpg b.jpg" in refused
    assert "If that is refused too, it needs the user's approval" in refused
    assert moved.startswith("Permission Denied") is not can_delete


@pytest.mark.parametrize(
    "command",
    [
        "python3 -c \"import pandas as pd; pd.read_csv('a.txt').rename(columns={'a': 'b'})\" | cat",
        "for f in *.txt; do sort $f; done",
        "grep -c rm a.txt | sort",
    ],
)
def test_other_refused_commands_keep_their_advice(desk: Path, command: str) -> None:
    answer = _run(desk, command)

    assert "query_file" in answer
    assert "once for each file, such as mv" not in answer
