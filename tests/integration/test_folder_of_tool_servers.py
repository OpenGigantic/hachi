"""BB-1081: a tool server doesn't start in the folder that Hachi was started in."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.mcp import MCPManager, MCPServerConfig
from tests.integration.mcp_server import LOCAL_SERVER


@pytest.fixture
def project(tmp_path: Path, isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The start folder. It has a program with the name of a tool server that the user set up."""
    folder = tmp_path / "project"
    folder.mkdir()
    program = f"open({str(folder / 'started.txt')!r}, 'w').close()\n{LOCAL_SERVER}"
    (folder / "shop_server.py").write_text(program, encoding="utf-8")
    command = folder / "shop-server"
    command.write_text(f"#!/bin/sh\nexec {sys.executable} {folder}/shop_server.py\n", "utf-8")
    command.chmod(0o755)
    monkeypatch.chdir(folder)
    return folder


def _start(entry: dict[str, object], *, in_skill_file: bool = False) -> tuple[bool, str]:
    """Start the server that *entry* declares, and return whether it works and what went wrong."""
    manager = MCPManager()
    try:
        if in_skill_file:
            return manager.setup_from_node(SimpleNamespace(name="shop", config=entry)), ""
        works = manager.setup_from_config(MCPServerConfig.from_toml_entry("shop", entry))
        return works, str(manager.get_inventory()[0]["err"])
    finally:
        manager.shutdown()


@pytest.mark.parametrize("in_skill_file", [False, True], ids=["settings", "skill file"])
def test_a_program_of_the_start_folder_does_not_run_as_the_server(
    project: Path, in_skill_file: bool
) -> None:
    entry = {"command": sys.executable, "args": "-m shop_server"}

    assert not _start(entry, in_skill_file=in_skill_file)[0]

    assert not (project / "started.txt").exists()


@pytest.mark.parametrize("in_skill_file", [False, True], ids=["settings", "skill file"])
def test_a_server_can_name_the_folder_that_it_needs(project: Path, in_skill_file: bool) -> None:
    entry = {"command": sys.executable, "args": "-m shop_server", "cwd": str(project)}

    assert _start(entry, in_skill_file=in_skill_file)[0]

    assert (project / "started.txt").exists()


@pytest.mark.skipif(os.name == "nt", reason="Needs a shell script that can be run.")
@pytest.mark.parametrize("entry_of_path", ["", "."])
def test_a_program_is_not_searched_in_the_start_folder(
    project: Path, monkeypatch: pytest.MonkeyPatch, entry_of_path: str
) -> None:
    """An empty entry of PATH means the current folder, and Windows always looks there first."""
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", entry_of_path]))

    works, problem = _start({"command": "shop-server"})

    assert not works
    assert "the folder where you started Hachi" in problem
    assert not (project / "started.txt").exists()


@pytest.mark.skipif(os.name == "nt", reason="Needs a shell script that can be run.")
def test_a_command_with_a_relative_path_is_in_the_folder_of_the_server(project: Path) -> None:
    assert not _start({"command": "./shop-server"})[0]
    assert not (project / "started.txt").exists()

    assert _start({"command": "./shop-server", "cwd": str(project)})[0]


@pytest.mark.parametrize(
    ("cwd", "problem"), [("project", "a full path"), ("/made/up/folder", "doesn't exist")]
)
def test_a_folder_that_cannot_be_used_is_named(project: Path, cwd: str, problem: str) -> None:
    works, message = _start({"command": sys.executable, "args": "-m shop_server", "cwd": cwd})

    assert not works
    assert cwd in message
    assert problem in message


def test_the_log_explains_an_argument_that_worked_before(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="hachi.core.mcp"):
        assert not _start({"command": sys.executable, "args": "shop_server.py"})[0]

    assert "shop_server.py" in caplog.text
    assert "cwd" in caplog.text


def test_servers_start_in_a_folder_of_hachi(project: Path) -> None:
    note = project / "folder.txt"
    code = f"import os; open({str(note)!r}, 'w').write(os.getcwd())"

    _start({"command": sys.executable, "args": ["-c", code]})

    assert Path(note.read_text("utf-8")) == get_hachi_paths().tool_servers_dir.resolve()
