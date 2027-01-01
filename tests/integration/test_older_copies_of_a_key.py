"""Deleting a key that was saved in more than one place, by command and over HTTP."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import keyring
import pytest
from keyring.backends import fail, null
from keyring.errors import KeyringLocked
from typer.testing import CliRunner, Result

from hachi.cli.main import app
from hachi.core.config import (
    forget_provider_api_key,
    get_hachi_paths,
    persist_provider_api_key_with_fallback,
    preview_project_env,
    trust_project_env,
)
from hachi.core.security import create_default_secret_store
from tests.integration.gateway_restarts import run_gateway, run_world

NAME = "OPENAI_API_KEY"
OLD = "sk-made-up-old"
NEW = "sk-made-up-new"
PASSPHRASE = "made-up-passphrase"
DELETES = [["unset", NAME], ["secrets", "--delete", NAME]]


@pytest.fixture(autouse=True)
def desk(isolated_hachi_home: object, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A computer whose keychain is open, with no passphrase set."""
    monkeypatch.delenv("HACHI_SECRET_PASSPHRASE", raising=False)
    monkeypatch.delenv(NAME, raising=False)
    usual = keyring.get_keyring()
    yield
    keyring.set_keyring(usual)


@contextmanager
def over_ssh() -> Iterator[None]:
    """The same computer from outside: the keychain is locked, and there is a passphrase."""

    def refuse(*_args: object) -> None:
        raise KeyringLocked("locked")

    with pytest.MonkeyPatch.context() as patch:
        for operation in ("get_password", "set_password", "delete_password"):
            patch.setattr(keyring, operation, refuse)
        patch.setenv("HACHI_SECRET_PASSPHRASE", PASSPHRASE)
        yield


@contextmanager
def with_env(name: str, value: str) -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(name, value)
        yield


def in_env_file() -> object:
    return with_env("HACHI_SECRET_STORE", "dotenv")


def run(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


def shown(result: Result) -> str:
    return " ".join(result.output.split())


def save(value: str, name: str = NAME) -> None:
    create_default_secret_store().set(name, value)


def saved(name: str = NAME) -> str | None:
    return create_default_secret_store().get(name)


def env_file() -> Path:
    return get_hachi_paths().config_dir / ".env"


def as_an_earlier_version_recorded_it() -> None:
    """Keep only what a version that didn't list older copies wrote about each key."""
    path = get_hachi_paths().secrets_metadata_file
    rows = json.loads(path.read_text(encoding="utf-8"))
    kept = ("name", "backend", "labels")
    rows = {name: {key: row[key] for key in kept} for name, row in rows.items()}
    path.write_text(json.dumps(rows), encoding="utf-8")


@pytest.mark.parametrize("command", DELETES)
def test_an_older_copy_in_the_encrypted_file_is_named(command: list[str]) -> None:
    """BB-800: saved over SSH, saved again at the desk, and deleted there."""
    with over_ssh():
        save(OLD)
    save(NEW)

    first, second = run(*command), run(*command)

    assert saved() is None
    for result in (first, second):
        assert (result.exit_code, type(result.exception)) == (1, SystemExit), result.output
        assert "encrypted file" in shown(result)
        assert "HACHI_SECRET_PASSPHRASE" in shown(result)
    with with_env("HACHI_SECRET_PASSPHRASE", PASSPHRASE):
        assert saved() == OLD
        as_told = run(*command)
        assert (as_told.exit_code, saved()) == (0, None), as_told.output


@pytest.mark.parametrize("command", DELETES)
def test_an_older_copy_in_the_keychain_is_named(command: list[str]) -> None:
    """BB-800: saved at the desk, saved again over SSH, and deleted there."""
    save(OLD)
    with over_ssh():
        save(NEW)
        first, second = run(*command), run(*command)
        assert saved() is None

    for result in (first, second):
        assert (result.exit_code, type(result.exception)) == (1, SystemExit), result.output
        assert "keychain" in shown(result)
        assert "Unlock it" in shown(result)
    assert saved() == OLD
    as_told = run(*command)
    assert (as_told.exit_code, saved()) == (0, None), as_told.output


@pytest.mark.parametrize("command", DELETES)
@pytest.mark.parametrize("keychain", [fail.Keyring, null.Keyring])
def test_a_missing_keychain_that_held_the_key_is_named(
    command: list[str], keychain: Callable[[], keyring.backend.KeyringBackend]
) -> None:
    """BB-800: a session without the desktop finds no keychain at all."""
    save(OLD)
    usual = keyring.get_keyring()
    keyring.set_keyring(keychain())
    with with_env("HACHI_SECRET_PASSPHRASE", PASSPHRASE):
        save(NEW)
        result = run(*command)
        assert saved() is None
    keyring.set_keyring(usual)

    assert result.exit_code == 1, result.output
    assert "still in the keychain" in shown(result)
    assert saved() == OLD


@pytest.mark.parametrize("command", DELETES)
def test_every_copy_goes_when_hachi_can_open_each_store(command: list[str]) -> None:
    """BB-800: the delete reaches the keychain, the encrypted file, and Hachi's .env."""
    with over_ssh():
        save(OLD)
    with in_env_file():
        save(OLD)
    save(NEW)

    with with_env("HACHI_SECRET_PASSPHRASE", PASSPHRASE):
        result = run(*command)

    assert result.exit_code == 0, result.output
    assert "copy" not in result.output
    assert OLD not in env_file().read_text(encoding="utf-8")
    assert saved() is None
    with over_ssh():
        assert saved() is None


def test_following_the_advice_leaves_no_copy_in_the_keychain() -> None:
    """BB-800: the first command says to delete again with HACHI_SECRET_STORE=dotenv."""
    save(OLD)
    with in_env_file():
        save(NEW)

    refused = run("unset", NAME)
    with in_env_file():
        as_told = run("unset", NAME)

    assert (refused.exit_code, as_told.exit_code) == (1, 0), as_told.output
    assert "HACHI_SECRET_STORE=dotenv" in shown(refused)
    assert saved() is None
    assert NEW not in env_file().read_text(encoding="utf-8")


@pytest.mark.parametrize("newer", [None, NEW])
@pytest.mark.parametrize("command", DELETES)
def test_with_the_env_file_in_use_the_keychain_is_named_and_left_alone(
    monkeypatch: pytest.MonkeyPatch, command: list[str], newer: str | None
) -> None:
    """BB-800: HACHI_SECRET_STORE=dotenv never opens the keychain, so it can't clear it."""
    save(OLD)

    def touched(*_args: object) -> None:
        raise AssertionError("the keychain was opened")

    with in_env_file(), monkeypatch.context() as watched:
        for operation in ("get_password", "set_password", "delete_password"):
            watched.setattr(keyring, operation, touched)
        if newer:
            save(newer)
        first, second = run(*command), run(*command)

    for result in (first, second):
        assert (result.exit_code, type(result.exception)) == (1, SystemExit), result.output
        assert "HACHI_SECRET_STORE=keyring" in shown(result)
    assert saved() == OLD
    assert run(*command).exit_code == 0
    assert saved() is None


@pytest.mark.parametrize("command", DELETES)
def test_a_key_that_setup_put_in_the_env_file_is_deleted(command: list[str]) -> None:
    """BB-800: setup falls back to that file, and unset then said that there was no key."""
    keyring.set_keyring(fail.Keyring())
    persist_provider_api_key_with_fallback("openai-compatible", NEW, api_key_env=NAME)

    result = run(*command)

    assert result.exit_code == 0, result.output
    assert NEW not in env_file().read_text(encoding="utf-8")


@pytest.mark.parametrize("command", DELETES)
def test_a_closed_file_that_may_hold_a_copy_is_named_for_a_key_of_an_earlier_version(
    command: list[str],
) -> None:
    """BB-800: earlier versions recorded only the last store of a key."""
    with over_ssh():
        save(OLD)
    save(NEW)
    as_an_earlier_version_recorded_it()

    result, again = run(*command), run("unset", NAME)

    assert result.exit_code == 0, result.output
    assert "may still be in the encrypted file" in shown(result)
    assert "HACHI_SECRET_PASSPHRASE" in shown(result)
    assert again.exit_code == 1
    assert "encrypted file" in shown(again)


@pytest.mark.parametrize("command", DELETES)
def test_a_key_with_one_copy_is_deleted_without_a_warning(command: list[str]) -> None:
    """BB-800: other keys in a store that is closed say nothing about this one."""
    with over_ssh():
        save(OLD, "ANOTHER_KEY")
    save(NEW)

    at_the_desk = run(*command)
    with over_ssh():
        save(NEW)
        from_outside = run(*command)

    for result in (at_the_desk, from_outside):
        assert result.exit_code == 0, result.output
        assert "copy" not in result.output
        assert "Note" not in result.output


def test_an_older_copy_is_named_over_http() -> None:
    """BB-800: the route answered 200 while the encrypted file still had the key."""
    with over_ssh():
        save(OLD, "cred:X")
    save(NEW, "cred:X")

    with run_world(), run_gateway() as gateway:
        first = gateway.http.delete("/runtime/secrets/X")
        second = gateway.http.delete("/runtime/secrets/X")

    assert saved("cred:X") is None
    for response in (first, second):
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "key_store_unusable"
        assert "encrypted file" in response.json()["message"]
        assert "HACHI_SECRET_PASSPHRASE" in response.json()["message"]
    assert "was deleted" in first.json()["message"]
    assert "wasn't deleted" in second.json()["message"]


def test_clearing_every_key_says_what_it_left() -> None:
    """BB-800: reauth must not report success, or stop at the first key that it can't clear."""
    with over_ssh():
        save(OLD, "A_KEY")
    save(NEW, "B_KEY")

    result = run("reauth", "--yes")

    assert (result.exit_code, type(result.exception)) == (1, SystemExit), result.output
    assert "successfully" not in result.output
    assert "HACHI_SECRET_PASSPHRASE" in shown(result)
    assert saved("B_KEY") is None


@pytest.mark.parametrize("last", ["keyring", "dotenv"])
def test_a_rejected_key_stays_in_no_store_that_hachi_can_open(last: str) -> None:
    """BB-801: the wizard forgets a key that the provider refused."""
    save(OLD)
    with in_env_file():
        save(NEW)
    if last == "keyring":
        save(NEW)

    forget_provider_api_key("openai-compatible", api_key_env=NAME)

    assert saved() is None
    assert NEW not in env_file().read_text(encoding="utf-8")
    assert run("unset", NAME).exit_code == 1
    assert NAME not in [row.get("name") for row in create_default_secret_store().list_metadata()]


@pytest.mark.parametrize("in_use", ["dotenv", "keyring"])
def test_a_line_that_was_removed_isnt_called_a_variable_of_the_shell(
    monkeypatch: pytest.MonkeyPatch, in_use: str
) -> None:
    """BB-803: Hachi loads its own .env when it starts, so a new shell changes nothing."""
    with in_env_file():
        save(OLD)
    if in_use == "keyring":
        save(NEW)
    monkeypatch.setenv(NAME, OLD)  # What the start of Hachi makes of the line.

    with with_env("HACHI_SECRET_STORE", in_use):
        result = run("unset", NAME)

    assert result.exit_code == 0, result.output
    assert OLD not in env_file().read_text(encoding="utf-8")
    assert "shell" not in result.output


@pytest.mark.parametrize("command", DELETES)
def test_a_line_that_a_person_typed_with_spaces_goes_too(command: list[str]) -> None:
    """BB-800: Hachi loads such a line when it starts, so a delete has to find it."""
    save(NEW)
    env_file().write_text(f"OTHER = kept\n{NAME} = '{OLD}'\n# {NAME}=\n", encoding="utf-8")

    result = run(*command)

    assert result.exit_code == 0, result.output
    assert env_file().read_text(encoding="utf-8") == f"OTHER = kept\n# {NAME}=\n"


def test_a_variable_of_the_shell_is_still_named(monkeypatch: pytest.MonkeyPatch) -> None:
    with in_env_file():
        save(OLD)
        monkeypatch.setenv(NAME, "sk-made-up-shell")
        result = run("unset", NAME)

    assert result.exit_code == 0, result.output
    assert "is still set in the current shell session" in shown(result)


@pytest.mark.parametrize("is_saved", [True, False])
def test_a_line_in_the_env_file_of_the_folder_is_named_as_that(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_saved: bool
) -> None:
    """BB-803: Hachi also loads the .env file of a trusted folder that it starts in."""
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(f"{NAME}=sk-made-up-project\n", encoding="utf-8")
    trust_project_env(preview_project_env(project))
    monkeypatch.chdir(project)
    monkeypatch.setenv(NAME, "sk-made-up-project")
    if is_saved:
        save(OLD)

    result = run("unset", NAME)

    assert result.exit_code == (0 if is_saved else 1), result.output
    assert "shell" not in result.output
    assert str(project / ".env") in result.output.replace("\n", "")


def test_a_key_in_a_locked_keychain_isnt_called_unset() -> None:
    """BB-802: get said that the key wasn't set."""
    save(OLD)

    with over_ssh():
        locked = run("get", NAME)
        never_saved = run("get", "NEVER_SAVED")
    opened = run("get", NAME)

    assert (locked.exit_code, type(locked.exception)) == (1, SystemExit), locked.output
    assert "not set" not in locked.output
    assert "keychain" in shown(locked)
    assert OLD not in locked.output
    assert (never_saved.exit_code, "not set" in never_saved.output) == (0, True)
    assert (opened.exit_code, "not set" in opened.output) == (0, False)
