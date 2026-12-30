"""Tests for `hachi secrets --set` value handling and non-interactive use."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import keyring
import pytest
from keyring.backends import fail
from typer.testing import CliRunner

from hachi.cli.commands.providers import secrets
from hachi.cli.main import app
from hachi.core.config import get_hachi_paths

runner = CliRunner()


def _store() -> MagicMock:
    return MagicMock()


def _patch_store(store: MagicMock):
    return patch(
        "hachi.cli.commands.providers.create_default_secret_store",
        return_value=store,
    )


def test_inline_value_is_stored_without_a_terminal() -> None:
    store = _store()
    with _patch_store(store):
        result = runner.invoke(app, ["secrets", "--set", "ANTHROPIC_API_KEY=sk-test"])
    assert result.exit_code == 0
    assert "ANTHROPIC_API_KEY" in result.output
    store.set.assert_called_once_with(
        "ANTHROPIC_API_KEY",
        "sk-test",
        metadata={"name": "ANTHROPIC_API_KEY", "labels": {"source": "cli"}},
    )


def test_inline_value_keeps_equals_signs() -> None:
    store = _store()
    with _patch_store(store):
        result = runner.invoke(app, ["secrets", "--set", "CUSTOM_KEY=a=b=c"])
    assert result.exit_code == 0
    store.set.assert_called_once_with(
        "CUSTOM_KEY",
        "a=b=c",
        metadata={"name": "CUSTOM_KEY", "labels": {"source": "cli"}},
    )


def test_name_without_value_reports_inline_form_without_a_terminal() -> None:
    store = _store()
    with _patch_store(store):
        result = runner.invoke(app, ["secrets", "--set", "ANTHROPIC_API_KEY"])
    assert result.exit_code == 1
    assert "NAME=VALUE" in result.output
    assert "ANTHROPIC_API_KEY=<your-key>" in result.output
    store.set.assert_not_called()


def test_empty_inline_value_is_rejected() -> None:
    store = _store()
    with _patch_store(store):
        result = runner.invoke(app, ["secrets", "--set", "ANTHROPIC_API_KEY="])
    assert result.exit_code == 1
    store.set.assert_not_called()


def test_name_without_value_prompts_in_a_terminal(monkeypatch) -> None:
    store = _store()
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(
        "hachi.cli.commands.providers.typer.prompt",
        lambda *args, **kwargs: "sk-typed",
    )
    with _patch_store(store):
        secrets(list_only=False, delete=None, check=False, set_key="ANTHROPIC_API_KEY")
    store.set.assert_called_once_with(
        "ANTHROPIC_API_KEY",
        "sk-typed",
        metadata={"name": "ANTHROPIC_API_KEY", "labels": {"source": "cli"}},
    )


@pytest.mark.parametrize("command", [["secrets", "--set", "MY_KEY=v"], ["set", "MY_KEY=v"]])
def test_without_a_keychain_the_error_names_the_way_out(
    isolated_hachi_home: object, command: list[str]
) -> None:
    """BB-780: both commands ended in a traceback."""
    usual = keyring.get_keyring()
    keyring.set_keyring(fail.Keyring())
    try:
        result = runner.invoke(app, command)
    finally:
        keyring.set_keyring(usual)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    shown = " ".join(result.output.split())
    assert "Nothing was saved" in shown
    assert "HACHI_SECRET_STORE=dotenv" in shown
    assert str(get_hachi_paths().config_dir / ".env") in result.output.replace("\n", "")
