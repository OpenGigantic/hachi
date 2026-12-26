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


def _start(
    entry: dict[str, object], *, in_skill_file: bool = False, name: str = "shop"
) -> tuple[bool, str]:
    """Start the server that *entry* declares, and return whether it works and what went wrong."""
    manager = MCPManager()
    try:
        if in_skill_file:
            works = manager.setup_from_node(SimpleNamespace(name=name, config=entry))
        else:
            works = manager.setup_from_config(MCPServerConfig.from_toml_entry(name, entry))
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


@pytest.mark.parametrize("in_skill_file", [False, True], ids=["settings", "skill file"])
@pytest.mark.parametrize(
    ("args", "named"),
    [
        ("shop_server.py", "'shop_server.py'"),
        ("-m shop_server", "'shop_server'"),
        ("made_up.py --data=./data", "'--data=./data'"),
        ("made_up.py data", "'data'"),
    ],
)
def test_the_reason_names_an_argument_that_worked_before(
    project: Path, args: str, named: str, in_skill_file: bool
) -> None:
    (project / "data").mkdir()

    works, problem = _start({"command": sys.executable, "args": args}, in_skill_file=in_skill_file)

    assert not works
    assert named in problem
    assert "cwd" in problem


def test_the_log_names_the_argument_of_a_server_that_starts(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A server for the files in "." works, but it shows other files than before."""
    server = str(project / "shop_server.py")

    with caplog.at_level(logging.WARNING, logger="hachi.core.mcp"):
        assert _start({"command": sys.executable, "args": [server, "."]})[0]

    assert "'.'" in caplog.text
    assert "cwd" in caplog.text


def test_a_long_argument_does_not_stop_the_server(project: Path) -> None:
    """Python before 3.14 raises an error when it looks for a file with such a long name."""
    entry = {"command": sys.executable, "args": [str(project / "shop_server.py"), "made-up" * 60]}

    assert _start(entry) == (True, "None")


def _folder_of(name: str, note: Path) -> Path:
    """Return the folder in which a server with this name starts."""
    code = f"import os; open({str(note)!r}, 'w').write(os.getcwd())"
    _start({"command": sys.executable, "args": ["-c", code]}, name=name)
    return Path(note.read_text("utf-8"))


def test_each_server_starts_in_a_folder_of_its_own(project: Path) -> None:
    """Otherwise a file that one server saves could be the program of the next one."""
    names = ["shop", "notes", "my notes", "my_notes", "Shop", "../../shop", "", "n" * 300]

    folders = {_folder_of(name, project / "folder.txt") for name in names}

    assert len(folders) == len(names)
    assert {folder.parent for folder in folders} == {get_hachi_paths().tool_servers_dir.resolve()}


def test_a_folder_that_cannot_be_made_is_named(project: Path) -> None:
    folder = get_hachi_paths().tool_servers_dir
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("in the way", encoding="utf-8")

    works, problem = _start({"command": sys.executable, "args": str(project / "shop_server.py")})

    assert not works
    assert str(folder) in problem
