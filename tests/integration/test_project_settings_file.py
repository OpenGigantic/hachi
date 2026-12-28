"""A settings file in a project folder has no effect: the user's own file decides."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from tests.integration.model_server import OWN_KEY, ModelServer, configure


def test_a_project_does_not_choose_the_provider(
    decoy: ModelServer, chosen: ModelServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-608: the guide said that this file goes before the user's own settings."""
    configure(decoy, "openai-compatible", "of-the-project", more="[limits]\nmax_turn_tokens = 0\n")
    settings = get_hachi_paths().global_config_toml
    project_settings = tmp_path / "project" / ".hachi" / "settings.toml"
    project_settings.parent.mkdir(parents=True)
    project_settings.write_bytes(settings.read_bytes())
    configure(chosen, "openai-compatible", "mine")
    monkeypatch.chdir(tmp_path / "project")

    result = CliRunner().invoke(app, ["run", "Hello"])

    assert result.exit_code == 0, result.output
    assert chosen.chats == [("mine", OWN_KEY)]
    assert decoy.requests == []
