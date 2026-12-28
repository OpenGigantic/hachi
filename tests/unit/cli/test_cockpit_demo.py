"""BB-440: ``hachi cockpit`` shows sample data only when it is asked to."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.tui.cockpit.app import CockpitApp


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Return a list that gets, for each cockpit that opens, whether it has a gateway."""
    lives: list[bool] = []
    monkeypatch.delenv("HACHI_GATEWAY_URL", raising=False)
    monkeypatch.setattr(CockpitApp, "run", lambda self: lives.append(self.cockpit_data.is_live))
    return lives


def test_without_a_gateway_it_says_what_to_do(opened: list[bool]) -> None:
    result = CliRunner().invoke(app, ["cockpit"])
    assert result.exit_code == 2
    assert "hachi run" in result.output
    assert "--demo" in result.output
    assert opened == []


@pytest.mark.parametrize(
    ("args", "is_live"),
    [(["--demo"], False), (["--base-url", "http://gateway.test"], True)],
)
def test_the_demo_and_the_gateway_are_named(
    opened: list[bool], args: list[str], is_live: bool
) -> None:
    result = CliRunner().invoke(app, ["cockpit", *args])
    assert result.exit_code == 0
    assert opened == [is_live]
