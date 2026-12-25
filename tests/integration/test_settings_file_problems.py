"""What the user sees when ``settings.toml`` holds a mistake (BB-1357)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths

BAD_VALUE = '[limits]\nmax_session_cost_usd = "lots"\n'
MISSPELLED = "[limits]\nmax_sesion_cost_usd = 1\n"

Hachi = Callable[..., Result]


@pytest.fixture
def hachi(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> Hachi:
    """Return a function that runs a command with these lines in ``settings.toml``."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    # If Hachi ever ran on its defaults here, the request would go to this missing proxy.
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


@pytest.mark.parametrize(
    ("lines", "key", "suggestion"),
    [
        (BAD_VALUE, "limits.max_session_cost_usd", "number"),
        (MISSPELLED, "limits.max_sesion_cost_usd", "limits.max_session_cost_usd"),
    ],
    ids=["bad value", "misspelled key"],
)
def test_config_validate_reports_the_file_the_key_and_a_suggestion(
    hachi: Hachi, lines: str, key: str, suggestion: str
) -> None:
    """BB-1357: a bad value ended in a traceback, and a misspelled key passed."""
    result = hachi(lines, "config-validate", "--json")

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    [problem] = [check for check in json.loads(result.stdout)["checks"] if not check["ok"]]
    assert problem["file"] == str(get_hachi_paths().global_config_toml)
    assert problem["key"] == key
    assert suggestion in problem["suggestion"]


def test_config_validate_reports_every_problem_at_once(hachi: Hachi) -> None:
    result = hachi(BAD_VALUE + "max_sesion_cost_usd = 1\n[limitz]\n", "config-validate")

    assert result.exit_code == 1
    for key in ("limits.max_session_cost_usd", "limits.max_sesion_cost_usd", "limitz"):
        assert key in result.stdout


def test_config_validate_names_a_file_that_cannot_be_parsed(hachi: Hachi) -> None:
    """BB-1357: the parse error didn't say which file it was about."""
    result = hachi("[limits\n", "config-validate", "--json")

    assert result.exit_code == 1
    [problem] = [check for check in json.loads(result.stdout)["checks"] if not check["ok"]]
    assert problem["file"] == str(get_hachi_paths().global_config_toml)
    assert "line 6" in problem["detail"]


def test_config_validate_names_a_bad_environment_variable(
    hachi: Hachi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HACHI_PERMISSION_TIER", "guidd")

    result = hachi("", "config-validate")

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "permissions.tier" in result.stdout
    assert "environment" in result.stdout


def test_start_warns_about_a_misspelled_key_and_carries_on(
    hachi: Hachi, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-1357: a cap with a misspelled name was dropped without a word."""
    result = hachi(MISSPELLED, "run", "do it")

    assert "limits.max_sesion_cost_usd" in caplog.text
    assert "limits.max_session_cost_usd" in caplog.text
    # It gets as far as asking the model, which isn't there.
    assert "Error:" in result.stderr


@pytest.mark.parametrize("lines", [BAD_VALUE, "[limits\n"], ids=["bad value", "broken file"])
def test_run_stops_at_a_settings_file_it_cannot_use(hachi: Hachi, lines: str) -> None:
    """BB-1357: the hint said to set an API key, or Hachi ran without the user's limits."""
    result = hachi(lines, "run", "do it")

    assert (result.exit_code, result.stdout) == (1, "")
    assert str(get_hachi_paths().global_config_toml) in result.stderr
    assert "hachi config-validate" in result.stderr
    assert "API key" not in result.stderr


def test_doctor_names_the_bad_value(hachi: Hachi) -> None:
    """BB-1357: doctor ended in a traceback."""
    result = hachi(BAD_VALUE, "doctor")

    assert isinstance(result.exception, SystemExit)
    assert "limits.max_session_cost_usd" in result.stderr
