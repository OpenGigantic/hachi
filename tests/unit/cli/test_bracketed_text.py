"""Text in square brackets reaches the reader instead of vanishing as Rich markup."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths

# Rich reads "[memory]" as a style, as in "pip install 'hachi-og[memory]'".
BRACKETED = "a-model[memory]"


@pytest.fixture(autouse=True)
def bracketed_settings(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(f'[provider]\nkind = "ollama"\nmodel = "{BRACKETED}"\n', encoding="utf-8")


@pytest.mark.parametrize(("command", "times"), [("doctor", 2), ("config", 1)])
def test_a_report_keeps_text_in_brackets(command: str, times: int) -> None:
    """BB-445: ``hachi doctor`` told the user to run ``pip install 'hachi-og'``."""
    result = CliRunner().invoke(app, [command])

    assert result.output.count(BRACKETED) == times


def test_the_secret_list_keeps_text_in_brackets(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-445: ``hachi secrets --list`` prints names the user chose."""
    monkeypatch.setenv("HACHI_SECRET_STORE", "dotenv")
    runner = CliRunner()
    runner.invoke(app, ["secrets", "--set", "KEY[memory]=v"])

    result = runner.invoke(app, ["secrets", "--list"])

    assert "KEY[memory]" in result.output


def test_a_skill_list_shows_each_role() -> None:
    """BB-445: ``hachi skill list`` prints the role in brackets, and Rich removed it."""
    skills = get_hachi_paths().skills_dir
    skills.mkdir(parents=True, exist_ok=True)
    (skills / "greet.og").write_text(
        "::meta\n  title: Greeting\n\n::node[greet]\n->[:role=skill]\n->[:keywords=hello]\n\n"
        "::dense\nSay hello.\n",
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, ["skill", "list"])

    assert "greet [skill]  hello" in result.output
