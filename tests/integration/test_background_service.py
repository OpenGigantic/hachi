"""The service that `hachi daemon install` sets up can start, or Hachi says why it can't."""

from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.core.security import create_default_secret_store
from hachi.daemon import build_launchd_plist

KEY = "ANTHROPIC_API_KEY"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty home on macOS, where a call of `launchctl` does nothing."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", _does_nothing)
    return tmp_path


def _does_nothing(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0, stdout="", stderr="")


def _choose(kind: str, model: str) -> None:
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(f'[provider]\nkind = "{kind}"\nmodel = "{model}"\n', encoding="utf-8")


def _install() -> str:
    result = CliRunner().invoke(app, ["daemon", "install"])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def _command_of_the_service(home: Path) -> list[str]:
    [service] = (home / "Library/LaunchAgents").glob("*.plist")
    command: list[str] = plistlib.loads(service.read_bytes())["ProgramArguments"]
    return command


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
def test_the_service_starts_when_hachi_is_not_on_the_path(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-543: the service called a Python that didn't have Hachi."""
    monkeypatch.setenv("PATH", str(tmp_path))
    _install()
    command = _command_of_the_service(home)
    monkeypatch.undo()

    shown = subprocess.run([*command, "--help"], capture_output=True, text=True, cwd=tmp_path)

    assert shown.returncode == 0, shown.stderr
    assert "gateway" in shown.stdout


def test_a_folder_name_with_an_ampersand_stays_whole() -> None:
    """BB-543: macOS couldn't read the service file."""
    program, log = "/Users/a & b/bin/hachi", Path("/Users/a & b/<logs>/gateway.log")

    service = plistlib.loads(build_launchd_plist([program, "gateway"], log).encode())

    assert service["ProgramArguments"] == [program, "gateway"]
    assert service["StandardOutPath"] == service["StandardErrorPath"] == str(log)


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
@pytest.mark.usefixtures("home")
def test_a_key_that_is_only_in_the_terminal_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-544: the installation looked fine, and the service ended each time it started."""
    _choose("anthropic", "claude-haiku-5-5")
    monkeypatch.setenv(KEY, "only-in-this-terminal")

    said = _install()

    assert f"hachi secrets --set {KEY}=<your-key>" in said
    assert "only-in-this-terminal" not in said


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
@pytest.mark.usefixtures("home")
@pytest.mark.parametrize("where", ["keyring", "dotenv"])
def test_a_saved_key_needs_no_warning(monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    _choose("anthropic", "claude-haiku-5-5")
    monkeypatch.setenv("HACHI_SECRET_STORE", where)
    create_default_secret_store().set(KEY, "saved")
    monkeypatch.delenv("HACHI_SECRET_STORE")

    assert "hachi secrets" not in _install()


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
@pytest.mark.usefixtures("home")
def test_a_local_model_needs_no_key() -> None:
    _choose("ollama", "own-model")

    assert "hachi secrets" not in _install()


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
def test_the_shown_service_file_can_be_saved_and_used(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-545: long lines were broken in the middle of a path."""
    program = home / ("long-" * 20) / "hachi"
    program.parent.mkdir()
    program.touch(mode=0o755)
    monkeypatch.setenv("PATH", str(program.parent))

    shown = CliRunner().invoke(app, ["daemon", "install", "--dry-run"]).output

    service = plistlib.loads(shown[shown.index("<?xml") :].encode())
    assert service["ProgramArguments"][0] == str(program.resolve())
