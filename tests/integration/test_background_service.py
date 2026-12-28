"""The service that `hachi daemon install` sets up can start, or Hachi says why it can't."""

from __future__ import annotations

import contextlib
import plistlib
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest
from keyring.errors import PasswordDeleteError
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.core.security import create_default_secret_store
from hachi.daemon import build_launchd_plist
from tests.integration.model_server import ModelServer

KEY = "ANTHROPIC_API_KEY"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """An empty home on macOS, where a call of `launchctl` does nothing."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", _does_nothing)
    yield tmp_path
    for name in (KEY, "OPENAI_API_KEY", "GROQ_API_KEY"):
        with contextlib.suppress(PasswordDeleteError):  # The keychain outlives a test.
            keyring.delete_password("hachi", name)
    for saved in (get_hachi_paths().global_config_toml, get_hachi_paths().config_dir / ".env"):
        saved.unlink(missing_ok=True)


def _does_nothing(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0, stdout="", stderr="")


def _choose(kind: str, model: str, more: str = "") -> None:
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    text = f'[provider]\nkind = "{kind}"\nmodel = "{model}"\n{more}'
    settings.write_text(text, encoding="utf-8")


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
@pytest.mark.parametrize(
    ("kind", "name", "address"),
    [
        ("anthropic", KEY, ""),
        ("anthropic", KEY, "https://api.anthropic.com"),
        ("openai-compatible", "OPENAI_API_KEY", "https://api.openai.com/v1"),
        ("groq", "GROQ_API_KEY", "https://api.groq.com/openai/v1"),
    ],
)
def test_a_saved_key_needs_no_warning(
    monkeypatch: pytest.MonkeyPatch, kind: str, name: str, address: str, where: str
) -> None:
    """BB-549: also when the settings write out the provider's own address."""
    written = f'base_url = "{address}"\n' if address else ""
    _choose(kind, "some-model", f'{written}api_key_env = "{name}"\n')
    monkeypatch.setenv("HACHI_SECRET_STORE", where)
    create_default_secret_store().set(name, "saved")
    monkeypatch.delenv("HACHI_SECRET_STORE")

    assert name not in _install()


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
@pytest.mark.usefixtures("home")
def test_an_address_that_only_the_terminal_has_does_not_matter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-549: the service doesn't see that address, and it finds the key."""
    _choose("openai-compatible", "some-model")
    create_default_secret_store().set("OPENAI_API_KEY", "saved")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/v1")

    assert "OPENAI_API_KEY" not in _install()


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

    shown = CliRunner().invoke(app, ["daemon", "install", "--dry-run"]).stdout

    service = plistlib.loads(shown.encode())
    assert service["ProgramArguments"][0] == str(program.resolve())


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
@pytest.mark.usefixtures("home")
def test_a_key_from_the_web_settings_needs_no_warning() -> None:
    """BB-549: the web app saves a key under a name of its own, and the service finds it there."""
    _choose("anthropic", "claude-haiku-5-5", 'api_key_ref = "provider:main"\n')
    create_default_secret_store().set("provider:main", "saved")

    assert KEY not in _install()


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
@pytest.mark.usefixtures("home")
def test_the_advice_for_a_server_of_ones_own_works(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-549: the client never takes the key of another server from the keychain by its name."""
    own = f'base_url = "{chosen.url}/v1"\napi_key_env = "MY_KEY"\n'
    _choose("openai-compatible", "own-model", own)
    monkeypatch.setenv("MY_KEY", "only-in-this-terminal")
    env_file = get_hachi_paths().config_dir / ".env"

    said = _install()
    env_file.write_text("MY_KEY=saved\n", encoding="utf-8")

    assert "hachi secrets" not in said
    assert f"MY_KEY=<your-key> to {env_file}".replace(" ", "") in said.replace(" ", "")
    assert "MY_KEY" not in _install()


@pytest.mark.skipif(sys.platform == "win32", reason="the service file is for macOS")
def test_no_service_is_installed_with_settings_that_stop_it(home: Path) -> None:
    """BB-549: the service was installed, and then the command ended with a traceback."""
    _choose("nonsense", "own-model")

    result = CliRunner().invoke(app, ["daemon", "install"])

    assert result.exit_code == 1
    assert "can't use your settings file" in " ".join(result.output.split())
    assert not (home / "Library/LaunchAgents").exists()
