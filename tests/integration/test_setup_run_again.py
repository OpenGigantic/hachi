"""Setup that runs again changes only what the person named."""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from typing import Any

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import OnboardingService, get_hachi_paths, save_permission_tier
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import OWN_KEY, ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

ROUTING = """\
[routing]
default_model = "mine"
[routing.capabilities]
coding = ["mine", "other"]
"""


def _run(*command: str, answers: str = "") -> str:
    result = CliRunner().invoke(app, list(command), input=answers)
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def _saved(table: str) -> dict[str, Any]:
    text = get_hachi_paths().global_config_toml.read_text(encoding="utf-8")
    found: dict[str, Any] = tomllib.loads(text).get(table, {})
    return found


@pytest.mark.parametrize(
    "command",
    [
        ("setup",),
        ("setup", "--tier", "enhanced"),
        ("setup", "--permission-tier", "sandbox"),
        ("quickstart", "--yes"),
        ("quickstart", "--yes", "--tier", "sandbox"),
    ],
    ids=" ".join,
)
def test_a_provider_that_nobody_named_stays_as_it_is(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    monkeypatch: pytest.MonkeyPatch,
    command: tuple[str, ...],
) -> None:
    """BB-604: a change of the permission tier sent the next chat to another company."""
    configure(chosen, "openai-compatible", "mine", more=ROUTING)
    before = _saved("provider")
    monkeypatch.setenv("HACHI_MODEL", "only-this-run")

    output = _run(*command)
    monkeypatch.delenv("HACHI_MODEL")
    boot().chat("Hello")

    after = _saved("provider")
    assert {name: after[name] for name in before} == before
    assert _saved("routing")["capabilities"]["coding"] == ["mine", "other"]
    assert chosen.chats == [("mine", OWN_KEY)]
    assert decoy.requests == []
    assert "openai-compatible" in output


def test_a_model_that_was_named_goes_to_the_same_server(
    decoy: ModelServer, chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    """BB-604: `quickstart --yes --model` chose another provider for the model."""
    configure(chosen, "openai-compatible", "mine")
    before = _saved("provider")

    _run("quickstart", "--yes", "--model", "new")
    boot().chat("Hello")

    after = _saved("provider")
    assert {name: after[name] for name in before} == {**before, "model": "new"}
    assert chosen.chats == [("new", OWN_KEY)]
    assert decoy.requests == []


def test_keeping_the_provider_in_the_menu_keeps_all_of_it(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-604: the menu saved the model of one run."""
    configure(chosen, "openai-compatible", "mine")
    before = _saved("provider")
    monkeypatch.setenv("HACHI_MODEL", "only-this-run")

    output = _run("quickstart", answers="1\n1\n\n")

    after = _saved("provider")
    assert "Keeping openai-compatible (mine)" in output
    assert {name: after[name] for name in before} == before


@pytest.mark.parametrize("command", [("setup",), ("setup", "--tier", "lightning")])
def test_a_chosen_default_is_still_chosen_after_setup_ran_again(
    monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    """BB-604: the next start replaced Anthropic, because another key was there too."""
    service = OnboardingService()
    provider = {"kind": "anthropic", "api_key_env": "ANTHROPIC_API_KEY"}
    service.apply_setup(service.build_tier_plan("recommended", {"provider": provider}))
    monkeypatch.delenv("ANTHROPIC_API_KEY")

    _run(*command)

    assert service.needs_setup() is False
    assert _saved("provider")["kind"] == "anthropic"


def test_a_tier_for_one_run_is_not_saved(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-604: `quickstart --yes` saved the tier in force, which the environment can name."""
    configure(chosen, "openai-compatible", "mine")
    save_permission_tier("unrestricted")
    rules = get_hachi_paths().permissions_file.read_text(encoding="utf-8")
    monkeypatch.setenv("HACHI_PERMISSION_TIER", "sandbox")

    _run("quickstart", "--yes")

    assert _saved("permissions")["tier"] == "unrestricted"
    assert get_hachi_paths().permissions_file.read_text(encoding="utf-8") == rules


@pytest.mark.parametrize(
    ("command", "tier"), [(("setup",), "lightning"), (("setup", "--tier", "enhanced"), "enhanced")]
)
def test_setup_names_the_tier_in_force(command: tuple[str, ...], tier: str) -> None:
    """BB-666: without --tier, setup said "Tier: None"."""
    assert f"Tier: {tier} " in _run(*command)
    assert f"Tier: {tier} " in _run("setup")
