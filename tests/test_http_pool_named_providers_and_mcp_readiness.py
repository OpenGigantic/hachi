"""Regression tests for Wave 2 PR 7: HTTP pool reuse, named providers, and MCP stdio readiness."""

from __future__ import annotations

import sys
import time
from typing import Any

from hachi.core.llm import (
    BaseLLMClient,
    Capability,
    LLMResponse,
    ModelDescriptor,
    ModelRegistry,
    ModelRouter,
    RoutingPolicy,
    RoutingSnapshot,
)
from hachi.core.mcp._client import StdioTransport
from hachi.core.providers.base import ProviderHealth
from hachi.core.providers.registry import ProviderRegistry
from hachi.core.resilience import RetryPolicy


class _StubClient(BaseLLMClient):
    def __init__(self, model: str) -> None:
        self.model = model

    def generate(self, *args: Any, **kwargs: Any) -> LLMResponse:
        del args, kwargs
        return LLMResponse(content="ok")

    def list_models(self) -> list[str]:
        return [self.model]


class _CountingProvider:
    def __init__(self, name: str, desc: ModelDescriptor) -> None:
        self.name = name
        self._desc = desc
        self.build_calls = 0

    def capabilities(self) -> set[Capability]:
        return set(self._desc.capabilities)

    def models(self) -> list[ModelDescriptor]:
        return [self._desc]

    def health(self) -> ProviderHealth:
        return ProviderHealth(provider=self.name, available=True, breaker="closed")

    def build_llm_client(self, model_id: str, **_opts: Any) -> BaseLLMClient:
        self.build_calls += 1
        return _StubClient(model_id)


def test_model_router_reuses_client_pool_across_new_turn_and_resets_on_snapshot() -> None:
    """ModelRouter.new_turn() must reuse built LLM clients while apply_snapshot() invalidates."""
    desc = ModelDescriptor(
        id="gpt-4o",
        provider="openai",
        capabilities=frozenset({Capability.REASONING}),
        context_window=128_000,
        max_output=4_096,
    )
    registry = ModelRegistry()
    registry.register(desc)
    provider = _CountingProvider("openai", desc)
    providers = ProviderRegistry()
    providers.register(provider)
    policy = RoutingPolicy(default_model="gpt-4o")
    resilience = RetryPolicy(max_attempts=1)

    router = ModelRouter(
        registry=registry,
        policy=policy,
        providers=providers,
        resilience=resilience,
    )

    first = router.select(Capability.REASONING)
    router.new_turn()
    second = router.select(Capability.REASONING)

    assert provider.build_calls == 1, f"Expected pooled client reuse, got {provider.build_calls}"
    assert getattr(first.client, "_inner", None) is getattr(second.client, "_inner", None)

    # Snapshot hot-reload invalidates the client pool so updated settings take effect.
    router.apply_snapshot(
        RoutingSnapshot(
            version=2,
            source="test",
            registry=registry,
            policy=policy,
            resilience=RetryPolicy(max_attempts=1, timeout_s=45.0),
        )
    )
    third = router.select(Capability.REASONING)
    assert provider.build_calls == 2
    assert getattr(third.client, "_inner", None) is not getattr(first.client, "_inner", None)


def test_provider_registry_registers_multiple_named_openai_compatible_providers() -> None:
    """Named additional providers of the same kind must coexist under their configured names."""
    config = {
        "provider": {"kind": "anthropic", "model": "claude-sonnet-4-5"},
        "providers": {
            "local_vllm": {
                "kind": "openai-compatible",
                "base_url": "http://127.0.0.1:8000/v1",
                "model": "qwen2.5",
            },
            "custom_gateway": {
                "kind": "openai-compatible",
                "base_url": "http://127.0.0.1:9000/v1",
                "model": "llama-3.3",
            },
            "anthropic_alt": {
                "kind": "anthropic",
                "model": "claude-haiku-4-5",
            },
        },
    }

    reg = ProviderRegistry.from_config(config)

    vllm = reg.get_by_name("local_vllm")
    gateway = reg.get_by_name("custom_gateway")
    anth_alt = reg.get_by_name("anthropic_alt")
    anth_primary = reg.get_by_name("anthropic")

    assert vllm is not None
    assert gateway is not None
    assert vllm is not gateway
    assert vllm._provider_config["base_url"] == "http://127.0.0.1:8000/v1"
    assert gateway._provider_config["base_url"] == "http://127.0.0.1:9000/v1"
    assert anth_alt is not None
    assert anth_primary is not None
    assert anth_alt is not anth_primary


def test_stdio_transport_starts_fast_without_7s_blind_sleep_and_detects_crash() -> None:
    """StdioTransport must start promptly without sleeping 7 s and still catch startup crashes."""
    healthy = StdioTransport(
        name="fast-ok",
        command=sys.executable,
        args=["-c", "import sys; sys.stdin.read()"],
    )
    t0 = time.monotonic()
    try:
        started = healthy.start()
        elapsed = time.monotonic() - t0
    finally:
        healthy.close()

    assert started is True
    assert elapsed < 1.5, (
        f"StdioTransport took {elapsed:.2f}s (expected < 1.5s, not 7s blind sleep)"
    )

    crashing = StdioTransport(
        name="fast-crash",
        command=sys.executable,
        args=["-c", "import sys; sys.exit(1)"],
    )
    t1 = time.monotonic()
    try:
        crashed_started = crashing.start()
        crash_elapsed = time.monotonic() - t1
    finally:
        crashing.close()

    assert crashed_started is False
    assert crash_elapsed < 1.5
