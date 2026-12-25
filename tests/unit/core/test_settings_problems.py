"""Finding misspelled keys and bad values in a parsed settings file (BB-1357)."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from hachi.core.config import find_bad_values, find_unknown_keys

EXAMPLE = Path(__file__).parents[3] / "settings.example.toml"


@pytest.mark.parametrize(
    ("text", "key", "meant"),
    [
        ("[limitz]\nmax_turn_tokens = 1", "limitz", "limits"),
        ("[limits]\nmax_sesion_cost_usd = 1", "limits.max_sesion_cost_usd", "max_session_cost_usd"),
        ("[agent]\nmax_turn_tokens = 1", "agent.max_turn_tokens", "limits.max_turn_tokens"),
        ("[providers.work]\nmodle = 'x'", "providers.work.modle", "providers.work.model"),
        ("[routing.resilience]\ntimeout = 5", "routing.resilience.timeout", "timeout_s"),
    ],
)
def test_misspelled_key_is_found_with_the_key_it_resembles(text: str, key: str, meant: str) -> None:
    """BB-1357: only the names of whole sections were checked."""
    [problem] = find_unknown_keys(tomllib.loads(text))

    assert problem.key == key
    assert meant in problem.suggestion


def test_key_that_resembles_nothing_is_found_without_a_guess() -> None:
    [problem] = find_unknown_keys({"agent": {"zzz": 1}})

    assert (problem.key, "Did you mean" in problem.suggestion) == ("agent.zzz", False)


def test_names_that_the_user_makes_up_are_not_reported() -> None:
    text = """
    [provider.headers]
    X-Tenant = "a"
    [providers.my-own-name]
    model = "m"
    [routing.capabilities]
    reasoning = ["m"]
    [capabilities.jira]
    enabled = true
    [mcp_servers.files]
    command = "npx"
    """

    assert find_unknown_keys(tomllib.loads(text)) == []


def test_example_settings_have_no_problems() -> None:
    table = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))

    assert find_unknown_keys(table) == []
    assert find_bad_values(table) == []


def test_bad_value_is_named_without_repeating_it() -> None:
    [problem] = find_bad_values({"limits": {"max_session_cost_usd": "sk-secret"}})

    assert problem.key == "limits.max_session_cost_usd"
    assert "number" in problem.reason
    assert "sk-secret" not in f"{problem.reason} {problem.suggestion}"


def test_misspelled_choice_gets_the_choice_it_resembles() -> None:
    [problem] = find_bad_values({"permissions": {"tier": "guidd"}})

    assert problem.key == "permissions.tier"
    assert problem.suggestion == 'Did you mean "guided"?'


@pytest.mark.parametrize("cap", [-1.0, float("inf"), float("nan")])
def test_cost_cap_that_could_not_stop_anything_is_a_bad_value(cap: float) -> None:
    """BB-1357: a cap of -1 or infinity passed the check and protected nothing (BB-1348)."""
    [problem] = find_bad_values({"limits": {"max_session_cost_usd": cap}})

    assert problem.key == "limits.max_session_cost_usd"
    assert "finite" in problem.reason
