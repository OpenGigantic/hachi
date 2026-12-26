"""Tests for `hachi reauth`, which deletes every saved key."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.security import CredentialVault

if TYPE_CHECKING:
    from pathlib import Path

runner = CliRunner()


@pytest.fixture(autouse=True)
def _saved_keys(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The encrypted file store refuses a deletion without a passphrase.
    monkeypatch.setenv("HACHI_SECRET_PASSPHRASE", "test-only")
    vault = CredentialVault()
    vault.set_token("OPENAI_API_KEY", "sk-model")
    vault.set_token("NOTION_TOKEN", "secret-notion")


def _saved_names() -> list[str]:
    return [row["name"] for row in CredentialVault().list_token_metadata()]


def test_declining_keeps_every_key() -> None:
    """BB-369: `hachi reauth` deleted every saved key without asking."""
    result = runner.invoke(app, ["reauth"], input="n\n")

    assert result.exit_code == 0
    assert _saved_names() == ["NOTION_TOKEN", "OPENAI_API_KEY"]
    assert CredentialVault().get_token("OPENAI_API_KEY") == "sk-model"


def test_question_names_the_keys_but_not_their_values() -> None:
    result = runner.invoke(app, ["reauth"], input="n\n")

    assert "OPENAI_API_KEY" in result.output
    assert "NOTION_TOKEN" in result.output
    assert "sk-model" not in result.output
    assert "secret-notion" not in result.output


def test_question_says_which_store_holds_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HACHI_SECRET_STORE", "dotenv")
    CredentialVault().set_token("TAVILY_API_KEY", "tv-search")

    result = runner.invoke(app, ["reauth"], input="n\n")

    assert "TAVILY_API_KEY (dotenv)" in result.output
    assert "OPENAI_API_KEY (keyring)" in result.output


def test_no_answer_keeps_every_key() -> None:
    result = runner.invoke(app, ["reauth"], input="")

    assert result.exit_code == 1
    assert _saved_names() == ["NOTION_TOKEN", "OPENAI_API_KEY"]


@pytest.mark.parametrize(("arguments", "answer"), [([], "y\n"), (["--yes"], "")])
def test_agreeing_deletes_every_key(arguments: list[str], answer: str) -> None:
    result = runner.invoke(app, ["reauth", *arguments], input=answer)

    assert result.exit_code == 0
    assert _saved_names() == []
    with pytest.raises(ValueError, match="not found"):
        CredentialVault().get_token("OPENAI_API_KEY")


def test_nothing_saved_asks_nothing() -> None:
    CredentialVault().clear_all()

    result = runner.invoke(app, ["reauth"], input="")

    assert result.exit_code == 0
    assert "No saved keys" in result.output
