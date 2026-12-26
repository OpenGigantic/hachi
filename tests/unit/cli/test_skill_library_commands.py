"""The skill commands know every skill that a session has, also the ones Hachi brings along."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.main import app
from hachi.core.config import get_hachi_paths

runner = CliRunner()
# It comes with Hachi, and setup copies it to the user's folder only when that is empty.
BUNDLED = "core_weather"


@pytest.fixture(autouse=True)
def empty_skills_folder(isolated_hachi_home: Path) -> None:
    """The user's folder exists and is empty, as after `hachi schedule list` on a new computer."""
    get_hachi_paths().skills_dir.mkdir(parents=True, exist_ok=True)


def test_the_list_has_the_skills_that_the_web_library_shows() -> None:
    """BB-448: the command said "No skills loaded" while the web library showed 65."""
    result = runner.invoke(app, ["skill", "list"])

    web_library = {node["name"] for node in _InProcessGatewayRuntime().get_og_graph()["nodes"]}
    listed = {line.split(" [")[0] for line in result.output.splitlines()}
    assert BUNDLED in web_library
    assert web_library <= listed


@pytest.mark.parametrize("command", ["show", "deps", "changelog", "export", "traverse"])
def test_a_bundled_skill_can_be_looked_up(command: str) -> None:
    result = runner.invoke(app, ["skill", command, BUNDLED])

    assert result.exit_code == 0, result.output
    assert BUNDLED in result.output


def test_the_search_finds_a_bundled_skill() -> None:
    result = runner.invoke(app, ["skill", "search", "weather", "--json"])

    assert BUNDLED in [match["name"] for match in json.loads(result.output)["matches"]]


def test_the_users_own_version_wins() -> None:
    own = get_hachi_paths().skills_dir / "mine.og"
    own.write_text(
        "::node[my_skill]\n->[:role=skill]\n->[:keywords=mine]\n\n::dense\nMine.\n",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["skill", "show", "my_skill", "--json"])

    assert json.loads(result.output)["dense"] == "Mine."
