"""Saving and deleting API keys on a computer without a keychain, by command and over HTTP."""

from __future__ import annotations

from collections.abc import Iterator

import keyring
import pytest
from keyring.backends import fail
from keyring.errors import KeyringLocked
from typer.testing import CliRunner, Result

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.core.security import create_default_secret_store
from tests.integration.gateway_restarts import run_gateway, run_world

KEY = "sk-made-up-value"
RIGHT = "made-up-passphrase"
WRONG = "another-passphrase"


@pytest.fixture
def no_keychain(isolated_hachi_home: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("HACHI_SECRET_PASSPHRASE", raising=False)
    usual = keyring.get_keyring()
    keyring.set_keyring(fail.Keyring())
    yield
    keyring.set_keyring(usual)


def run(*args: str, typed: str | None = None) -> Result:
    return CliRunner().invoke(app, list(args), input=typed)


def shown(result: Result) -> str:
    return " ".join(result.output.split())


def ended_with_a_message(result: Result) -> bool:
    return result.exit_code == 1 and isinstance(result.exception, SystemExit)


def save_encrypted(monkeypatch: pytest.MonkeyPatch, name: str = "MY_KEY") -> None:
    monkeypatch.setenv("HACHI_SECRET_PASSPHRASE", RIGHT)
    create_default_secret_store().set(name, KEY)


def is_kept(monkeypatch: pytest.MonkeyPatch, name: str = "MY_KEY") -> bool:
    monkeypatch.setenv("HACHI_SECRET_PASSPHRASE", RIGHT)
    return create_default_secret_store().get(name) is not None


def test_the_provider_form_says_why_no_key_was_saved(no_keychain: None) -> None:
    """BB-784: the form for another provider answered 500."""
    with run_world() as world, run_gateway() as gateway:
        form = {"name": "other", "kind": "openai-compatible", "model": "m", "api_key": KEY}
        response = gateway.http.post("/config/providers", json={**form, "base_url": world.base_url})
        saved = gateway.http.get("/config/providers").text

    assert response.status_code == 400, response.text
    assert "HACHI_SECRET_STORE=dotenv" in response.json()["message"]
    assert str(get_hachi_paths().config_dir) not in response.text
    assert KEY not in response.text
    assert '"other"' not in saved


def test_the_secret_route_leaves_out_the_path(no_keychain: None) -> None:
    """BB-784: the answer named the full path of the .env file."""
    with run_world(), run_gateway() as gateway:
        response = gateway.http.post("/runtime/secrets", json={"name": "X", "value": KEY})

    assert response.status_code == 400
    assert "wasn't saved" in response.json()["message"]
    assert ".env" in response.json()["message"]
    assert str(get_hachi_paths().config_dir) not in response.text


@pytest.mark.parametrize(
    "command",
    [["set", f"OTHER={KEY}"], ["secrets", "--set", f"OTHER={KEY}"], ["get", "MY_KEY"]],
)
def test_a_wrong_passphrase_is_named(
    no_keychain: None, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    """BB-784: saving ended in a traceback, and get said that the key wasn't set."""
    save_encrypted(monkeypatch)
    monkeypatch.setenv("HACHI_SECRET_PASSPHRASE", WRONG)

    result = run(*command)

    assert ended_with_a_message(result), result.output
    assert "HACHI_SECRET_PASSPHRASE doesn't open the saved keys" in shown(result)
    assert "not set" not in result.output
    assert KEY not in result.output
    assert WRONG not in result.output


def test_a_wrong_passphrase_is_named_over_http(
    no_keychain: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-784: the route answered 500."""
    save_encrypted(monkeypatch)
    monkeypatch.setenv("HACHI_SECRET_PASSPHRASE", WRONG)

    with run_world(), run_gateway() as gateway:
        response = gateway.http.post("/runtime/secrets", json={"name": "Y", "value": KEY})

    assert response.status_code == 400, response.text
    assert "doesn't open the saved keys" in response.json()["message"]
    assert KEY not in response.text
    assert WRONG not in response.text
    assert is_kept(monkeypatch)


def test_telegram_setup_says_why_the_token_wasnt_saved(no_keychain: None) -> None:
    """BB-784: setup ended in a traceback. It stops at the save, so no bot starts."""
    result = run("channel", "telegram", "--setup", typed="1:made-up\n")

    assert ended_with_a_message(result), result.output
    assert "Nothing was saved" in shown(result)
    assert "HACHI_SECRET_STORE=dotenv" in shown(result)


@pytest.mark.parametrize("command", [["unset", "MY_KEY"], ["secrets", "--delete", "MY_KEY"]])
def test_an_encrypted_key_is_deleted_without_a_keychain(
    no_keychain: None, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    """BB-785: the delete stopped at the keychain."""
    save_encrypted(monkeypatch)

    result = run(*command)

    assert result.exit_code == 0, result.output
    assert not is_kept(monkeypatch)


def test_an_encrypted_key_is_deleted_over_http(
    no_keychain: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-785: the route answered 500."""
    save_encrypted(monkeypatch, "cred:X")

    with run_world(), run_gateway() as gateway:
        response = gateway.http.delete("/runtime/secrets/X")

    assert response.status_code == 200, response.text
    assert not is_kept(monkeypatch, "cred:X")


@pytest.mark.parametrize("passphrase", [None, WRONG])
@pytest.mark.parametrize("command", [["unset", "MY_KEY"], ["secrets", "--delete", "MY_KEY"]])
def test_a_delete_that_fails_says_so(
    no_keychain: None,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    passphrase: str | None,
) -> None:
    """BB-785: unset warned and exited 0, and secrets --delete ended in a traceback."""
    save_encrypted(monkeypatch)
    if passphrase:
        monkeypatch.setenv("HACHI_SECRET_PASSPHRASE", passphrase)
    else:
        monkeypatch.delenv("HACHI_SECRET_PASSPHRASE")

    result = run(*command)

    assert ended_with_a_message(result), result.output
    assert "wasn't deleted" in shown(result)
    assert "HACHI_SECRET_PASSPHRASE" in shown(result)
    assert is_kept(monkeypatch)


def test_a_delete_over_http_that_fails_says_so(
    no_keychain: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-785: the route answered 500."""
    save_encrypted(monkeypatch, "cred:X")
    monkeypatch.delenv("HACHI_SECRET_PASSPHRASE")

    with run_world(), run_gateway() as gateway:
        response = gateway.http.delete("/runtime/secrets/X")
        absent = gateway.http.delete("/runtime/secrets/NEVER_SAVED")

    assert response.status_code == 400, response.text
    assert "wasn't deleted" in response.json()["message"]
    assert absent.status_code == 200, absent.text
    assert is_kept(monkeypatch, "cred:X")


@pytest.mark.parametrize("command", [["unset", "MY_KEY"], ["secrets", "--delete", "MY_KEY"]])
def test_a_key_in_the_keychain_is_deleted_without_a_passphrase(
    isolated_hachi_home: object,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
) -> None:
    """BB-785: with a keychain and no passphrase, the delete still reported a failure."""
    monkeypatch.delenv("HACHI_SECRET_PASSPHRASE", raising=False)
    create_default_secret_store().set("MY_KEY", KEY)

    result = run(*command)

    assert result.exit_code == 0, result.output
    assert "could not" not in result.output
    assert create_default_secret_store().get("MY_KEY") is None


@pytest.mark.parametrize("refusal", ["delete_password", "get_password"])
def test_a_keychain_that_refuses_to_delete_is_reported(
    isolated_hachi_home: object, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    """BB-785: a refused delete was reported as done, and the key stayed."""
    create_default_secret_store().set("MY_KEY", KEY)

    def refuse(*_args: object) -> None:
        raise KeyringLocked("locked")

    with monkeypatch.context() as locked:
        locked.setattr(keyring, refusal, refuse)
        result = run("unset", "MY_KEY")

    assert ended_with_a_message(result), result.output
    assert "wasn't deleted" in shown(result)
    assert create_default_secret_store().get("MY_KEY") == KEY


def test_a_key_in_the_env_file_isnt_reported_as_deleted_without_that_setting(
    no_keychain: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-785: unset must not say that a key is gone while its line stays in .env."""
    with monkeypatch.context() as as_told:
        as_told.setenv("HACHI_SECRET_STORE", "dotenv")
        create_default_secret_store().set("MY_KEY", KEY)

    result = run("unset", "MY_KEY")

    assert ended_with_a_message(result), result.output
    assert "HACHI_SECRET_STORE=dotenv" in shown(result)
    assert KEY in (get_hachi_paths().config_dir / ".env").read_text(encoding="utf-8")


@pytest.mark.parametrize("command", [["unset", "MY_KEY"], ["secrets", "--delete", "MY_KEY"]])
def test_a_locked_keychain_doesnt_fail_the_delete_of_an_encrypted_key(
    isolated_hachi_home: object, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    """BB-785: over SSH the keychain is locked, and the key is in the encrypted file."""

    def refuse(*_args: object) -> None:
        raise KeyringLocked("locked")

    for operation in ("get_password", "set_password", "delete_password"):
        monkeypatch.setattr(keyring, operation, refuse)
    save_encrypted(monkeypatch)

    result = run(*command)

    assert result.exit_code == 0, result.output
    assert not is_kept(monkeypatch)
