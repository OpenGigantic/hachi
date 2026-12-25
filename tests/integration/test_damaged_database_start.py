"""Starting Hachi when one of its databases is damaged (BB-1355)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths

GARBAGE = b"not a database at all" * 500
NEEDED = ["sessions.db", "jobs.db", "memory_records.db"]

Hachi = Callable[..., Result]


@pytest.fixture
def hachi(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> Hachi:
    """Return a function that runs a command in a new home whose model can't be reached."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        '[provider]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
        'base_url = "http://127.0.0.1:9/v1"\napi_key_env = "OPENAI_API_KEY"\n',
        encoding="utf-8",
    )
    return lambda *args: CliRunner().invoke(app, list(args))


def _damage(name: str) -> Path:
    path = get_hachi_paths().state_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(GARBAGE)
    return path


@pytest.mark.parametrize("name", NEEDED)
def test_run_names_the_damaged_database_and_leaves_it_alone(hachi: Hachi, name: str) -> None:
    """BB-1355: the message was "file is not a database", with a hint to set an API key."""
    damaged = _damage(name)

    result = hachi("run", "do it")

    assert (result.exit_code, result.stdout) == (1, "")
    assert str(damaged) in result.stderr
    assert "hachi doctor --fix" in result.stderr
    assert "API key" not in result.stderr
    assert damaged.read_bytes() == GARBAGE


@pytest.mark.parametrize("command", ["gateway", "serve"])
def test_server_does_not_start_on_a_damaged_database(hachi: Hachi, command: str) -> None:
    """BB-1355: the gateway said it was ready, and then every session failed."""
    damaged = _damage("sessions.db")

    result = hachi(command, "--port", "0")

    assert result.exit_code == 1
    assert str(damaged) in result.stderr


@pytest.mark.parametrize(
    "command",
    [("session", "list", "--json"), ("session", "stats"), ("eval", "report")],
    ids=" ".join,
)
def test_command_names_the_damaged_database(hachi: Hachi, command: tuple[str, ...]) -> None:
    """BB-377: the command ended in a traceback."""
    damaged = _damage("sessions.db")

    result = hachi(*command)

    assert (result.exit_code, result.stdout) == (1, "")
    assert isinstance(result.exception, SystemExit)
    assert str(damaged) in result.stderr
    assert "hachi doctor --fix" in result.stderr
    assert damaged.read_bytes() == GARBAGE


def test_doctor_reports_damaged_databases_and_changes_nothing(hachi: Hachi) -> None:
    damaged = _damage("sessions.db")

    result = hachi("doctor", "--json")

    assert str(damaged) in result.stdout
    assert damaged.read_bytes() == GARBAGE


@pytest.mark.parametrize("name", NEEDED)
def test_doctor_fix_moves_the_file_aside_so_hachi_starts_again(hachi: Hachi, name: str) -> None:
    """BB-1355: nothing in Hachi helped the user to get going again."""
    damaged = _damage(name)

    fixed = hachi("doctor", "--fix")

    kept = list(damaged.parent.glob(f"{name}.damaged-*"))
    assert [path.read_bytes() for path in kept] == [GARBAGE]
    assert str(kept[0]) in fixed.stdout
    # The start gets as far as asking the model, which isn't there.
    again = hachi("run", "do it")
    assert again.stderr.startswith("Error:")
    assert "damaged" not in again.stderr


def test_damaged_attachments_database_does_not_stop_a_task(hachi: Hachi) -> None:
    damaged = _damage("files.db")

    result = hachi("run", "do it")

    assert str(damaged) in result.stderr
    assert "Hachi is starting" in result.stderr
    assert "Error:" in result.stderr
