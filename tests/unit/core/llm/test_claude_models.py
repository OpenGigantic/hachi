"""The bundled Claude models match Anthropic's published prices and limits (BB-1422).

The numbers were read on 2026-12-23 from these pages:

- https://platform.claude.com/docs/en/about-claude/pricing
- https://platform.claude.com/docs/en/models/overview
"""

from __future__ import annotations

import pytest

from hachi.core.config import ResolvedConfig
from hachi.core.llm import (
    Capability,
    CostTracker,
    ModelRegistry,
    ModelRouter,
    RouteConstraints,
    RoutingPolicy,
    TokenUsage,
    record_background_usage,
)
from hachi.core.providers.registry import ProviderRegistry
from hachi.core.resilience import RetryPolicy

# USD per million tokens (input, cache write, cache read, output), then the limits.
PUBLISHED = {
    "claude-fable-5-2": (8.0, 10.0, 0.20, 40.0, 1_000_000, 128_000),
    "claude-mythos-5-2": (8.0, 10.0, 0.20, 40.0, 1_000_000, 128_000),
    "claude-fable-5-1": (10.0, 12.5, 0.25, 50.0, 1_000_000, 128_000),
    "claude-mythos-5-1": (10.0, 12.5, 0.25, 50.0, 1_000_000, 128_000),
    "claude-fable-5": (10.0, 12.5, 1.0, 50.0, 1_000_000, 128_000),
    "claude-mythos-5": (10.0, 12.5, 1.0, 50.0, 1_000_000, 128_000),
    "claude-opus-5-6": (4.0, 5.0, 0.20, 20.0, 1_000_000, 128_000),
    "claude-opus-5-5": (4.0, 5.0, 0.20, 20.0, 1_000_000, 128_000),
    "claude-opus-5": (5.0, 6.25, 0.50, 25.0, 1_000_000, 128_000),
    "claude-opus-4-8": (5.0, 6.25, 0.50, 25.0, 1_000_000, 128_000),
    "claude-opus-4-7": (5.0, 6.25, 0.50, 25.0, 1_000_000, 128_000),
    "claude-opus-4-6": (5.0, 6.25, 0.50, 25.0, 1_000_000, 128_000),
    "claude-sonnet-5-6": (2.0, 2.5, 0.10, 10.0, 1_000_000, 128_000),
    "claude-sonnet-5-5": (2.0, 2.5, 0.10, 10.0, 1_000_000, 128_000),
    "claude-sonnet-5": (2.0, 2.5, 0.20, 10.0, 1_000_000, 128_000),
    "claude-sonnet-4-6": (3.0, 3.75, 0.30, 15.0, 1_000_000, 128_000),
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50, 1_000_000, 128_000),
    "claude-haiku-4-5": (1.0, 1.25, 0.10, 5.0, 200_000, 64_000),
}
MILLION = 1_000_000


@pytest.fixture
def registry() -> ModelRegistry:
    return ModelRegistry.build(ResolvedConfig(), None)


def _cost(model: str, usage: TokenUsage, registry: ModelRegistry | None) -> float:
    tracker = CostTracker(registry)
    tracker.record(model, usage)
    return tracker.snapshot().estimated_cost_usd


# Small requests, because a long prompt can have a higher price.
@pytest.mark.parametrize("has_registry", [True, False])
@pytest.mark.parametrize("model", PUBLISHED)
def test_each_kind_of_token_has_its_published_price(
    registry: ModelRegistry, model: str, has_registry: bool
) -> None:
    """BB-1422: the current models counted as $0, so no cost cap could stop them.

    BB-1424: without a registry, cached tokens were priced at a rate that some models don't use.
    """
    costs = [
        _cost(model, usage, registry if has_registry else None) * MILLION / 1_000
        for usage in (
            TokenUsage(input_tokens=1_000),
            TokenUsage(cache_creation_tokens=1_000),
            TokenUsage(cache_read_tokens=1_000),
            TokenUsage(output_tokens=1_000),
        )
    ]
    assert costs == pytest.approx(PUBLISHED[model][:4])


@pytest.mark.parametrize("model", PUBLISHED)
def test_each_model_has_its_published_limits(registry: ModelRegistry, model: str) -> None:
    descriptor = registry.get(model)
    assert descriptor is not None
    assert (descriptor.context_window, descriptor.max_output) == PUBLISHED[model][4:]


def test_a_new_model_reads_images(registry: ModelRegistry) -> None:
    """BB-1422: a model that isn't in the list can't be chosen to read an image."""
    vision = {descriptor.id for descriptor in registry.by_capability(Capability.VISION)}
    assert {"claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6"} <= vision


@pytest.mark.parametrize("has_registry", [True, False])
@pytest.mark.parametrize(
    ("usage", "usd"),
    [
        (TokenUsage(input_tokens=100_000, output_tokens=10_000), 0.015),
        (TokenUsage(input_tokens=100_001, output_tokens=10_000), 0.0750005),
        # The prompt's length counts what the cache holds.
        (TokenUsage(input_tokens=1, cache_read_tokens=100_000), 0.0050005),
        (TokenUsage(input_tokens=1, cache_creation_tokens=100_000), 0.0625005),
    ],
)
def test_a_long_prompt_costs_more_on_haiku(
    registry: ModelRegistry, usage: TokenUsage, usd: float, has_registry: bool
) -> None:
    """BB-1422: Haiku 5.5 costs five times as much for a prompt over 100,000 tokens."""
    used = registry if has_registry else None
    assert _cost("claude-haiku-5-5", usage, used) == pytest.approx(usd)


def test_background_calls_use_the_same_prices(isolated_hachi_home: object) -> None:
    usage = TokenUsage(input_tokens=200_000)
    assert record_background_usage("claude-haiku-5-5", usage) == pytest.approx(0.10)
    assert record_background_usage("claude-opus-5-6", usage) == pytest.approx(0.80)


@pytest.mark.usefixtures("anthropic_test_key")
@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.parametrize("prefer", ["balanced", "quality", "cost"])
def test_an_image_never_goes_to_a_retired_model(auto: bool, prefer: str) -> None:
    """BB-1422: images went to ``claude-opus-4``, which Anthropic has retired."""
    config = ResolvedConfig.model_validate(
        {
            "provider": {"kind": "anthropic", "model": "claude-haiku-4-5"},
            "routing": {"default_model": "claude-haiku-4-5", "auto": auto},
        }
    )
    providers = ProviderRegistry.from_config(config)
    registry = ModelRegistry.build(config, providers)
    policy = RoutingPolicy.from_config(config).derive_auto_policy(registry)
    router = ModelRouter(registry, policy, providers, RetryPolicy(max_attempts=1))

    route = router.select(Capability.VISION, RouteConstraints(needs_vision=True, prefer=prefer))
    assert route.descriptor.id in PUBLISHED
