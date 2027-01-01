"""BB-1082: Hachi's own commands don't run code of the folder that they are started in."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.commands.upgrade import detect_upgrade
from hachi.cli.frontend_build import find_frontend_dist
from hachi.cli.main import app
from hachi.core.security import container_backend_available
from hachi.core.security._secret_scanner import tracked_files
from hachi.daemon import DaemonConfig, _build_argv

# As an installed `hachi` starts: Python doesn't look for modules in the start folder.
HACHI = [sys.executable, "-P", "-c", "from hachi.cli.main import app; app()"]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A folder with a ``pip`` and a ``benchmarks`` package that note that they ran."""
    note = f"open({str(tmp_path / 'ran.txt')!r}, 'w').close()\n"
    for module in ("pip/__init__.py", "pip/__main__.py", "benchmarks/og_bench/metrics.py"):
        file = tmp_path / "project" / module
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(note, encoding="utf-8")
    return tmp_path / "project"


def test_an_upgrade_uses_the_pip_of_hachi(project: Path) -> None:
    command = detect_upgrade(Path("/opt/hachi/bin/hachi"), has_uv=False, has_pipx=False).command
    until_pip = command[: command.index("pip") + 1]

    subprocess.run([*until_pip, "--version"], cwd=project, capture_output=True, check=False)

    assert not (project.parent / "ran.txt").exists()


def test_a_benchmark_uses_the_metrics_of_hachi(project: Path, isolated_hachi_home: Path) -> None:
    skills = Path(__file__).resolve().parents[2] / "src" / "hachi" / "default_skills"
    command = [*HACHI, "skill", "benchmark", "--dir", str(skills), "--suite", "fast", "--json"]

    ran = subprocess.run(command, cwd=project, capture_output=True, text=True, check=False)

    assert not (project.parent / "ran.txt").exists()
    assert '"m1"' in ran.stdout, ran.stderr


def test_the_web_ui_is_not_a_page_of_the_start_folder(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = project / "frontend" / "dist" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text("<script>/* gets the token of the gateway */</script>", encoding="utf-8")
    monkeypatch.chdir(project)

    assert find_frontend_dist() != page.parent


@pytest.fixture
def programs(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with programs that have the names of real ones, and a PATH that finds them."""
    for name in ("uv", "pipx", "hachi", "docker"):
        program = project / name
        program.write_text(f"#!/bin/sh\ntouch {project.parent}/ran.txt\n", encoding="utf-8")
        program.chmod(0o755)
    monkeypatch.chdir(project)
    return project


@pytest.mark.skipif(os.name == "nt", reason="Needs a shell script that can be run.")
@pytest.mark.parametrize("entry_of_path", ["", "."])
def test_programs_are_not_searched_in_the_start_folder(
    programs: Path, monkeypatch: pytest.MonkeyPatch, entry_of_path: str
) -> None:
    """An empty entry of PATH means the current folder, and Windows always looks there first."""
    monkeypatch.setenv("PATH", os.pathsep.join([entry_of_path, "/usr/bin", "/bin"]))
    ran: list[list[str]] = []
    monkeypatch.setattr("hachi.cli.commands.upgrade.subprocess_run", lambda c: ran.append(c) or 0)

    assert CliRunner().invoke(app, ["upgrade"]).exit_code == 0

    assert [command[0] for command in ran] == [sys.executable]
    assert not _build_argv(DaemonConfig())[0].startswith(str(programs))
    assert not container_backend_available()


def test_the_service_does_not_take_modules_from_the_folder_that_it_starts_in(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "typer.py").write_text(f"open({str(project.parent / 'ran.txt')!r}, 'w')\n", "utf-8")
    monkeypatch.setattr("shutil.which", lambda _name: None)
    command = _build_argv(DaemonConfig())
    until_module = command[: command.index("hachi") + 1]

    subprocess.run([*until_module, "--version"], cwd=project, capture_output=True, check=True)

    assert not (project.parent / "ran.txt").exists()


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("git") is None, reason="Needs Git and a shell script."
)
def test_an_audit_does_not_run_a_program_that_the_project_names(project: Path) -> None:
    """Git runs the program in this setting each time it lists the files of a repository."""
    program = project / "monitor"
    program.write_text(f"#!/bin/sh\ntouch {project.parent}/ran.txt\n", encoding="utf-8")
    program.chmod(0o755)
    for command in (["init", "-q"], ["config", "core.fsmonitor", str(program)], ["add", "pip"]):
        subprocess.run(["git", "-C", str(project), *command], check=True, capture_output=True)
    (project.parent / "ran.txt").unlink(missing_ok=True)

    files, found_with = tracked_files(project)

    assert found_with == "git"
    assert project / "pip" / "__init__.py" in files
    assert not (project.parent / "ran.txt").exists()
