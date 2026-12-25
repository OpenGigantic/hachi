"""Which configured provider the router uses for a model (BB-1366)."""

from __future__ import annotations

import logging

import pytest

from hachi.core.config import ResolvedConfig
from hachi.core.llm import (
    Capability,
    ModelRegistry,
    ModelRouter,
    NoRouteError,
    RouteConstraints,
    RoutingPolicy,
)
from hachi.core.providers.registry import ProviderRegistry
from hachi.core.resilience import RetryPolicy

LOCAL = {"kind": "openai-compatible", "model": "qwen3", "base_url": "http://127.0.0.1:1/v1"}
CLOUD = {"kind": "openai-compatible", "model": "gpt-4o", "allowed_models": ["o3"]}
OLLAMA = {"kind": "ollama", "model": "llama3.1:8b"}
CLAUDE = {"kind": "anthropic", "model": "claude-opus-4-8"}


def _router(**sections: object) -> ModelRouter:
    config = ResolvedConfig.model_validate(sections)
    providers = ProviderRegistry.from_config(config)
    return ModelRouter(
        ModelRegistry.build(config, providers),
        RoutingPolicy.from_config(config),
        providers,
        RetryPolicy(max_attempts=1),
    )


def _provider_for(model: str, **sections: object) -> str:
    routing = {"capabilities": {"reasoning": [model]}}
    return _router(routing=routing, **sections).select(Capability.REASONING).descriptor.provider


@pytest.mark.usefixtures("anthropic_test_key")
@pytest.mark.parametrize(
    ("model", "provider"),
    [
        ("qwen3", "openai-compatible"),
        ("gpt-4o", "providers.cloud"),
        ("o3", "providers.cloud"),
        ("claude-sonnet-4-6", "anthropic"),
        ("a-model-nobody-lists", "openai-compatible"),
    ],
)
def test_a_model_goes_to_the_provider_that_lists_it_or_to_its_vendor(
    model: str, provider: str
) -> None:
    named = {"cloud": CLOUD, "claude": CLAUDE}
    assert _provider_for(model, provider=LOCAL, providers=named) == provider


@pytest.mark.parametrize("model", ["gpt-oss:20b", "gpt-oss", "gemini-lookalike:4b"])
def test_an_unlisted_ollama_model_stays_on_ollama(model: str) -> None:
    assert _provider_for(model, provider=OLLAMA, providers={"cloud": CLOUD}) == "ollama"


@pytest.mark.usefixtures("anthropic_test_key")
def test_a_model_without_a_configured_provider_is_refused_and_named(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING), pytest.raises(NoRouteError) as refused:
        _provider_for("claude-opus-4-8", provider=OLLAMA)

    assert "[providers]" in str(refused.value)
    assert "claude-opus-4-8" in caplog.text
    assert "allowed_models" in caplog.text


@pytest.mark.usefixtures("anthropic_test_key")
def test_an_unserved_default_model_is_refused() -> None:
    with pytest.raises(NoRouteError):
        _router(provider=OLLAMA, routing={"default_model": "claude-haiku-4-5"}).default_client()


def test_only_configured_providers_are_tried_after_the_first_fails() -> None:
    routing = {"capabilities": {"reasoning": ["claude-opus-4-8", "gemini-2.5-pro", "llama3.1:8b"]}}
    route = _router(provider=OLLAMA, routing=routing).select(Capability.REASONING)
    assert (route.descriptor.id, route.descriptor.provider) == ("llama3.1:8b", "ollama")


@pytest.mark.usefixtures("anthropic_test_key")
def test_a_text_turn_uses_the_default_model_when_no_list_names_one() -> None:
    router = _router(provider=CLAUDE, routing={"default_model": "claude-opus-4-8"})
    for capability in (Capability.REASONING, Capability.CODING, Capability.LONG_CONTEXT):
        assert router.select(capability).descriptor.id == "claude-opus-4-8"


@pytest.mark.usefixtures("anthropic_test_key")
def test_vision_without_a_list_uses_a_configured_provider() -> None:
    router = _router(provider=CLAUDE, routing={"default_model": "claude-haiku-4-5"})
    route = router.select(Capability.VISION, RouteConstraints(needs_vision=True))
    assert route.descriptor.provider == "anthropic"
