"""The setup wizard of the web app, run again on a home that already has a provider."""

from __future__ import annotations

import pytest

from hachi.core.config import get_hachi_paths, load_effective_config
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import ModelServer, configure

# What the wizard sends when the person changes only the safety level.
ONLY_SAFETY = {
    "tier": "lightning",
    "steps": ["welcome", "provider", "safety", "finish"],
    "answers": {"permission_tier": "sandbox"},
}


@pytest.mark.usefixtures("decoy")
def test_setup_without_a_provider_answer_keeps_the_saved_one(chosen: ModelServer) -> None:
    """BB-621: running the wizard again moved the chats from an own server to Anthropic."""
    configure(chosen, "openai-compatible", "mine")
    before = load_effective_config().provider

    with run_gateway() as gateway:
        shown = gateway.http.get("/setup").json()
        applied = gateway.http.post("/setup/apply", json={"plan": ONLY_SAFETY})
        gateway.say(gateway.open_session(), "Hello")

    assert shown["provider"] == {
        "kind": "openai-compatible",
        "model": "mine",
        "needs_key": False,
    }
    assert applied.status_code == 200, applied.text
    assert load_effective_config().provider == before
    assert [model for model, _key in chosen.chats] == ["mine"]


def test_setup_says_that_the_key_of_the_saved_provider_is_missing(
    isolated_hachi_home: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('[provider]\nkind = "groq"\nmodel = "m"\n', encoding="utf-8")

    with run_gateway() as gateway:
        shown = gateway.http.get("/setup").json()

    assert shown["provider"] == {"kind": "groq", "model": "m", "needs_key": True}
    assert shown["needs_setup"] is True


def test_setup_names_no_provider_before_somebody_chose_one(
    isolated_hachi_home: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with run_gateway() as gateway:
        assert gateway.http.get("/setup").json()["provider"] is None
