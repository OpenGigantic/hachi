"""`hachi config-set` and `config-get` work for the "Ask before…" switches."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths, load_effective_config, permissions_in_force

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

runner = CliRunner()
KEY = "permissions.ask_before.delete_files"


def test_a_switch_can_be_turned_off_and_on() -> None:
    """BB-447: the settings page can change the switches, and the command refused the key."""
    off = runner.invoke(app, ["config-set", KEY, "false"])

    assert off.exit_code == 0, off.output
    assert json.loads(runner.invoke(app, ["config-get", KEY, "--json"]).output) == {KEY: False}
    asks = permissions_in_force().gate.ask_before
    assert (asks.delete_files, asks.network_egress) == (False, True)

    runner.invoke(app, ["config-set", KEY, "true"])
    assert permissions_in_force().gate.ask_before.delete_files


@pytest.mark.parametrize("value", ["", "no", "falze", "2"])
def test_a_switch_takes_only_true_or_false(value: str) -> None:
    result = runner.invoke(app, ["config-set", KEY, value])

    assert result.exit_code == 1
    assert "true or false" in result.output
    assert load_effective_config().permissions.ask_before.delete_files is True


def test_an_unknown_switch_lists_the_keys_that_exist() -> None:
    result = runner.invoke(app, ["config-set", "permissions.ask_before.delete_file", "false"])

    assert result.exit_code == 1
    assert KEY in "".join(result.output.split("\n"))


def test_the_command_repairs_a_switch_that_hachi_cannot_read() -> None:
    """BB-447: the command could replace every unusable value except one of these."""
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('[permissions.ask_before]\ndelete_files = "sometimes"\n', encoding="utf-8")

    result = runner.invoke(app, ["config-set", KEY, "false"])

    assert result.exit_code == 0, result.output
    assert load_effective_config().permissions.ask_before.delete_files is False
