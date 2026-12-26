"""BB-1082: Hachi's own commands don't run code of the folder that they are started in."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from hachi.cli.commands.upgrade import detect_upgrade
from hachi.cli.frontend_build import find_frontend_dist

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
