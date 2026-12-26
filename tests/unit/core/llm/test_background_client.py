"""How a queued job names the provider that its conversation used (BB-1350)."""

from __future__ import annotations

import pytest

from hachi.core.config import ProviderSettings
from hachi.core.llm import identify_provider

LOCAL = "http://127.0.0.1:9000/v1"


@pytest.fixture(autouse=True)
def _no_addresses_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ANTHROPIC_BASE_URL", "OLLAMA_HOST", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


def _id(kind: str, base_url: str | None = None, model: str = "m") -> str:
    return identify_provider(ProviderSettings(kind=kind, model=model, base_url=base_url))


@pytest.mark.parametrize(
    ("kind", "own_address"),
    [
        ("openai-compatible", "https://api.openai.com/v1"),
        ("groq", "https://api.groq.com/openai/v1/"),
        ("ollama", "http://127.0.0.1:11434/v1"),
    ],
)
def test_a_provider_is_the_same_with_and_without_its_own_address(
    kind: str, own_address: str
) -> None:
    assert _id(kind) == _id(kind, own_address)


def test_another_kind_or_address_is_another_provider() -> None:
    ids = {
        _id("openai-compatible"),
        _id("openai-compatible", LOCAL),
        _id("ollama", LOCAL),
        _id("anthropic"),
    }
    assert len(ids) == 4


def test_another_model_is_the_same_provider() -> None:
    assert _id("ollama", LOCAL, model="a") == _id("ollama", LOCAL, model="b")


def test_an_address_from_the_environment_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _id("openai-compatible")
    monkeypatch.setenv("OPENAI_BASE_URL", LOCAL)
    assert _id("openai-compatible") == _id("openai-compatible", LOCAL) != before


def test_the_id_does_not_hold_the_address() -> None:
    provider_id = _id("openai-compatible", "https://user:hunter2@llm.example.com/v1")
    assert "hunter2" not in provider_id
    assert "example" not in provider_id
