"""What ``hachi doctor`` and ``hachi config-validate`` say about the settings in force."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths

_OWN_SERVER = '[provider]\nkind = "openai-compatible"\nmodel = "own"\nbase_url = "{address}"\n'


def _save(settings: str) -> None:
    path = get_hachi_paths().global_config_toml
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(settings, encoding="utf-8")


def _report(command: str) -> dict[str, Any]:
    report: dict[str, Any] = json.loads(CliRunner().invoke(app, [command, "--json"]).stdout)
    return report


def _key_check() -> dict[str, Any]:
    checks = _report("config-validate")["checks"]
    return next(check for check in checks if check["name"] == "provider_api_key")


@pytest.fixture(autouse=True)
def _no_key(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def test_an_own_server_without_a_key_is_valid() -> None:
    """BB-578: the check failed settings that ``hachi run`` works with."""
    _save(_OWN_SERVER.format(address="http://127.0.0.1:18080/v1"))

    assert _key_check()["ok"] is True
    assert _report("config-validate")["ok"] is True


@pytest.mark.parametrize("command", ["config-validate", "doctor"])
def test_the_vendors_own_address_needs_a_key(command: str) -> None:
    """BB-578: an address that is written out doesn't make OpenAI's server work without a key."""
    _save(_OWN_SERVER.format(address="https://api.openai.com/v1"))

    if command == "doctor":
        assert "No API key found" in _report("doctor")["provider_api_key"]
    else:
        assert _key_check()["ok"] is False


def test_doctor_shows_the_caps_in_force(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-579: a cap from the settings was shown as unset, and three caps weren't shown."""
    _save("[limits]\nmax_session_cost_usd = 3\nmax_daily_cost_usd = 10\nmax_turn_tokens = 0\n")
    monkeypatch.setenv("HACHI_MAX_SESSION_COST_USD", "7")  # The settings win.
    monkeypatch.setenv("HACHI_MAX_SESSION_TOKENS", "5000")

    report = _report("doctor")

    limits = report["safety_and_limits"]
    assert report["session_cost_cap_usd"] == limits["session_cost_cap_usd"] == 3.0
    assert limits["daily_cost_cap_usd"] == 10.0
    assert limits["turn_cost_cap_usd"] == "unset"
    assert limits["session_token_cap"] == 5000
    assert limits["turn_token_cap"] == "unset"  # 0 turns a cap off.


def test_a_missing_key_does_not_name_another_command() -> None:
    """BB-644: ``hachi serve`` told people to run ``hachi run`` afterwards."""
    _save(_OWN_SERVER.format(address="https://api.openai.com/v1"))

    result = CliRunner().invoke(app, ["serve", "--no-frontend"])

    assert result.exit_code != 0
    assert "Then start Hachi again." in result.output
