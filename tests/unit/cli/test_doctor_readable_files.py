"""`hachi doctor` tells which files Hachi can read, and how to add the others."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app

# Rich ignores COLUMNS if the output counts as a terminal and TERM is "dumb", as it can in CI.
_WIDE_OUTPUT = {"COLUMNS": "200", "TTY_COMPATIBLE": "0"}


@pytest.fixture(autouse=True)
def _pip_installation(
    isolated_hachi_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run as if Hachi was installed with pip, without the ``files`` extra."""
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
    for package in ("pypdf", "docx", "openpyxl"):
        monkeypatch.setitem(sys.modules, package, None)


def test_doctor_shows_the_command_that_adds_the_files_extra() -> None:
    """BB-453: the name in the brackets was missing, because Rich read it as a style."""
    result = CliRunner().invoke(app, ["doctor"], env=_WIDE_OUTPUT)

    command = "for PDF, Word, Excel run: pip install 'hachi-og[files]'"
    assert f"Readable files: text; {command}" in result.output
    assert f'"readable_files": "text; {command}"' in result.output


def test_doctor_reports_the_readable_files_as_json() -> None:
    result = CliRunner().invoke(app, ["doctor", "--json"])

    assert json.loads(result.output)["readable_files"].endswith("pip install 'hachi-og[files]'")
