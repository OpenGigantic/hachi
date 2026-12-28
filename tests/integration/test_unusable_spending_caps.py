"""A spending cap that could not stop anything ends the start (BB-373)."""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths, load_saved_settings

COST_CAPS = ("max_daily_cost_usd", "max_session_cost_usd", "max_turn_cost_usd")
TOKEN_CAPS = ("max_session_tokens", "max_turn_tokens")

Hachi = Callable[..., Result]


@pytest.fixture
def hachi(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> Hachi:
    """Return a function that runs a command with these lines in ``settings.toml``."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    # If a request ever left this test, it would go to this missing proxy.
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)

    def _hachi(extra: str, *args: str) -> Result:
        settings.write_text(
            '[provider]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
            'base_url = "http://127.0.0.1:9/v1"\napi_key_env = "OPENAI_API_KEY"\n' + extra,
            encoding="utf-8",
        )
        return CliRunner().invoke(app, list(args))

    return _hachi


@pytest.fixture
def taken_port() -> Iterator[str]:
    """Return a port that is in use, so a server that did start would fail at once."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        yield str(listener.getsockname()[1])


@pytest.mark.parametrize(
    ("name", "value"),
    [(name, value) for name in COST_CAPS for value in ("-1", "inf", "nan")]
    + [(name, "-1") for name in TOKEN_CAPS],
)
def test_run_refuses_a_cap_in_the_file(hachi: Hachi, name: str, value: str) -> None:
    """BB-373: Hachi ran without a cap, or with a daily cap that stopped every turn."""
    result = hachi(f"[limits]\n{name} = {value}\n", "run", "do it")

    assert (result.exit_code, result.stdout) == (1, "")
    assert str(get_hachi_paths().global_config_toml) in result.stderr
    assert f"limits.{name}" in result.stderr


@pytest.mark.parametrize(
    ("name", "value"),
    [(name, value) for name in COST_CAPS for value in ("-1", "inf", "lots")]
    + [(name, value) for name in TOKEN_CAPS for value in ("-1", "1.5")],
)
def test_run_refuses_a_cap_in_the_environment(
    hachi: Hachi, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    """BB-373: a value that isn't a number was dropped, and Hachi ran without a cap."""
    variable = f"HACHI_{name.upper()}"
    monkeypatch.setenv(variable, value)

    result = hachi("", "run", "do it")

    assert (result.exit_code, result.stdout) == (1, "")
    assert variable in result.stderr
    assert "API key" not in result.stderr


@pytest.mark.parametrize("command", [("gateway",), ("serve", "--no-frontend")])
def test_server_refuses_to_start_with_a_cap_it_cannot_enforce(
    hachi: Hachi, monkeypatch: pytest.MonkeyPatch, taken_port: str, command: tuple[str, ...]
) -> None:
    """BB-373: the gateway said it was running, and no session had the cap."""
    in_file = hachi("[limits]\nmax_turn_cost_usd = -1\n", *command, "--port", taken_port)
    monkeypatch.setenv("HACHI_MAX_DAILY_COST_USD", "inf")
    in_environment = hachi("", *command, "--port", taken_port)

    assert (in_file.exit_code, in_environment.exit_code) == (1, 1)
    assert "limits.max_turn_cost_usd" in in_file.output
    assert "HACHI_MAX_DAILY_COST_USD" in in_environment.output


def test_config_validate_names_the_variable(hachi: Hachi, monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-373: the check looked at the file only."""
    monkeypatch.setenv("HACHI_MAX_SESSION_TOKENS", "-5")

    result = hachi("", "config-validate")

    assert result.exit_code == 1
    assert "HACHI_MAX_SESSION_TOKENS" in result.stdout


def test_config_set_replaces_a_cap_that_stops_the_start(hachi: Hachi) -> None:
    """An earlier version could save a cap of -1, so a command must be able to fix it."""
    result = hachi(
        "[limits]\nmax_session_cost_usd = -1\n", "config-set", "session_cost_cap_usd", "2.5"
    )

    assert result.exit_code == 0
    assert load_saved_settings(get_hachi_paths()).limits.max_session_cost_usd == 2.5


@pytest.mark.parametrize(
    "command", [("config",), ("config-get",), ("config-set", "max_tokens", "9000")]
)
def test_settings_commands_name_a_cap_they_cannot_use(
    hachi: Hachi, command: tuple[str, ...]
) -> None:
    result = hachi("[limits]\nmax_session_cost_usd = -1\n", *command)

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "limits.max_session_cost_usd" in result.stdout


def test_cap_in_the_file_wins_over_a_bad_variable(
    hachi: Hachi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The variable has no effect here, so it is no reason to refuse the start."""
    monkeypatch.setenv("HACHI_MAX_SESSION_COST_USD", "-1")

    result = hachi("[limits]\nmax_session_cost_usd = 0\n", "config-validate")

    assert result.exit_code == 0
