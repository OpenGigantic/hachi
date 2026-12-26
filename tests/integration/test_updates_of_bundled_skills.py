"""An update of Hachi reaches its bundled skills, and leaves the ones that somebody changed."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.workspace import load_config
from tests.integration.model_server import ModelServer, configure

BUNDLED = Path(__file__).parents[2] / "src/hachi/default_skills"
CURRENCY = "general/currency.og"
BRIEFING = "google/morning_briefing.og"
MINE = "\n::node[my-notes]\n::dense\nAlways round to two digits.\n"


def _bundled(name: str) -> str:
    return (BUNDLED / name).read_text(encoding="utf-8")


def _currency_of_0_4_1() -> str:
    """Return the currency skill of version 0.4.1, whose service has moved since then."""
    return _bundled(CURRENCY).replace("api.frankfurter.dev/v1", "api.frankfurter.app")


@pytest.fixture
def skills(isolated_hachi_home: Path) -> Path:
    """The skills folder of somebody who has started Hachi before."""
    load_config()
    return get_hachi_paths().skills_dir


def test_a_copy_that_nobody_changed_is_updated(skills: Path) -> None:
    (skills / CURRENCY).write_text(_currency_of_0_4_1(), encoding="utf-8")

    load_config()

    assert (skills / CURRENCY).read_text(encoding="utf-8") == _bundled(CURRENCY)


def test_a_copy_with_windows_line_ends_is_updated_too(skills: Path) -> None:
    old = _currency_of_0_4_1().replace("\n", "\r\n")
    (skills / CURRENCY).write_bytes(old.encode("utf-8"))

    load_config()

    assert (skills / CURRENCY).read_text(encoding="utf-8") == _bundled(CURRENCY)


def test_a_changed_copy_stays_and_the_doctor_names_it(skills: Path) -> None:
    changed = _currency_of_0_4_1() + MINE
    (skills / CURRENCY).write_text(changed, encoding="utf-8")

    load_config()
    report = json.loads(CliRunner().invoke(app, ["doctor", "--json"]).stdout)
    summary = CliRunner().invoke(app, ["doctor"], env={"COLUMNS": "200"}).stdout

    assert (skills / CURRENCY).read_text(encoding="utf-8") == changed
    assert (report["skills_dir"], report["changed_bundled_skills"]) == (str(skills), [CURRENCY])
    assert f"Skills you changed, so updates skip them: {CURRENCY}" in summary


def test_a_skill_that_somebody_deleted_does_not_come_back(skills: Path) -> None:
    (skills / CURRENCY).unlink()

    load_config()

    assert not (skills / CURRENCY).exists()


def test_a_change_to_a_skill_of_a_service_outlives_the_next_start(
    decoy: ModelServer, chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    configure(chosen, more="[capabilities.google]\nenabled = true\n")
    boot()
    briefing = get_hachi_paths().skills_dir / BRIEFING
    changed = _bundled(BRIEFING) + MINE
    briefing.write_text(changed, encoding="utf-8")

    boot()

    assert briefing.read_text(encoding="utf-8") == changed
