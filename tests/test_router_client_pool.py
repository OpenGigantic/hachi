"""Regression tests for ModelRouter HTTP client pooling, key rotation, and close cleanup."""

from __future__ import annotations

from typing import Any

from hachi.core.llm._routing.capability import Capability
from hachi.core.llm._routing.descriptor import ModelDescriptor
from hachi.core.llm._routing.policy import RoutingPolicy
from hachi.core.llm._routing.registry import ModelRegistry
from hachi.core.llm._routing.router import ModelRouter
from hachi.core.llm._routing.snapshot import RoutingSnapshot
from hachi.core.providers.base import ProviderHealth
from hachi.core.providers.openai_compat_provider import OpenAICompatProvider
from hachi.core.providers.registry import ProviderRegistry
from hachi.core.resilience import RetryPolicy


class _FakeSecretStore:
    """In-memory SecretStore double that supports key rotation between turns."""

    def __init__(self, initial: dict[str, str]) -> None:
        self._values = dict(initial)

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def set(self, name: str, value: str) -> None:
        self._values[name] = value


class _ClosableFakeClient:
    """Minimal raw LLM client stub that records close() calls."""

    def __init__(self, model: str, api_key: str | None = None, base_url: str | None = None) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _CountingProvider:
    """Provider double that counts build_llm_client calls and returns closable clients."""

    name = "openai"

    def __init__(
        self,
        *,
        provider_config: dict[str, Any] | None = None,
        secret_store: _FakeSecretStore | None = None,
    ) -> None:
        self._provider_config: dict[str, Any] = provider_config or {"kind": "openai"}
        self._secret_store = secret_store
        self.build_calls = 0
        self.clients: list[_ClosableFakeClient] = []
        self._health = ProviderHealth(provider=self.name)

    def capabilities(self) -> set[Capability]:
        return {Capability.REASONING}

    def models(self) -> list[ModelDescriptor]:
        return []

    def build_llm_client(self, model_id: str, **opts: Any) -> Any:
        self.build_calls += 1
        key_ref = self._provider_config.get("api_key_ref")
        key = self._secret_store.get(str(key_ref)) if (key_ref and self._secret_store) else None
        client = _ClosableFakeClient(
            model=model_id,
            api_key=key,
            base_url=self._provider_config.get("base_url"),
        )
        self.clients.append(client)
        return client

    def health(self) -> ProviderHealth:
        return self._health

    def update_health(self, health: ProviderHealth) -> None:
        self._health = health


def _descriptor(model_id: str) -> ModelDescriptor:
    return ModelDescriptor(
        id=model_id,
        provider="openai",
        capabilities=frozenset({Capability.REASONING, Capability.CODING}),
        context_window=128_000,
        max_output=16_384,
    )


def _make_router(
    provider: Any,
    *,
    default_model: str = "gpt-4o-mini",
    extra_models: tuple[str, ...] = (),
    capabilities: dict[Capability, list[str]] | None = None,
) -> tuple[ModelRouter, ModelRegistry, RoutingPolicy]:
    registry = ModelRegistry()
    for model_id in (default_model, *extra_models):
        registry.register(_descriptor(model_id))
    policy = RoutingPolicy(default_model=default_model, capabilities=capabilities or {})
    providers = ProviderRegistry()
    providers.register(provider)
    router = ModelRouter(
        registry=registry,
        policy=policy,
        providers=providers,
        resilience=RetryPolicy(),
    )
    return router, registry, policy


def test_model_router_reuses_pooled_client_across_turns_and_closes_on_snapshot() -> None:
    """ModelRouter reuses raw clients across new_turn() and closes dropped ones on snapshot."""
    provider = _CountingProvider()
    router, registry, policy = _make_router(provider)

    c1 = router.default_client()
    router.new_turn()
    c2 = router.default_client()

    assert provider.build_calls == 1
    assert c1.model == c2.model == "gpt-4o-mini"
    first_raw = provider.clients[0]
    assert not first_raw.closed

    snap = RoutingSnapshot(
        version=2,
        registry=registry,
        policy=policy,
        resilience=RetryPolicy(),
        source="reload",
    )
    router.apply_snapshot(snap)
    assert first_raw.closed

    c3 = router.default_client()
    assert provider.build_calls == 2
    assert c3.model == "gpt-4o-mini"
    assert provider.clients[-1] is not first_raw


def test_apply_snapshot_closes_every_pooled_model() -> None:
    """A routing snapshot drops and closes all pooled models, not only the default."""
    provider = _CountingProvider()
    router, registry, policy = _make_router(
        provider,
        extra_models=("gpt-4o",),
        capabilities={Capability.CODING: ["gpt-4o"]},
    )
    router.default_client()
    router.select(Capability.CODING)
    assert len(provider.clients) == 2
    assert not any(client.closed for client in provider.clients)

    router.apply_snapshot(
        RoutingSnapshot(
            version=2,
            registry=registry,
            policy=policy,
            resilience=RetryPolicy(),
            source="reload",
        )
    )

    assert all(client.closed for client in provider.clients)
    assert router._client_pool._entries == {}  # type: ignore[attr-defined]


def test_model_router_rebuilds_and_closes_pooled_client_when_api_key_rotates() -> None:
    """Rotating the API key between two messages must rebuild and close the stale client."""
    secrets = _FakeSecretStore({"OPENAI_API_KEY": "sk-first-key"})
    provider = _CountingProvider(
        provider_config={
            "kind": "openai",
            "api_key_ref": "OPENAI_API_KEY",
            "base_url": "https://api.openai.com/v1",
        },
        secret_store=secrets,
    )
    router, _, _ = _make_router(provider)

    c1 = router.default_client()
    assert provider.build_calls == 1
    assert provider.clients[-1].api_key == "sk-first-key"
    first_raw = provider.clients[0]

    # Same key on the next turn reuses the pooled client.
    router.new_turn()
    c2 = router.default_client()
    assert provider.build_calls == 1
    assert c1.model == c2.model == "gpt-4o-mini"
    assert not first_raw.closed

    # Rotate the key in the secret store before the next message.
    secrets.set("OPENAI_API_KEY", "sk-rotated-key")
    router.new_turn()
    c3 = router.default_client()

    assert provider.build_calls == 2
    assert first_raw.closed
    assert provider.clients[-1] is not first_raw
    assert provider.clients[-1].api_key == "sk-rotated-key"
    assert c3.model == "gpt-4o-mini"


def test_model_router_rebuilds_pooled_client_when_headers_change() -> None:
    """Changing provider headers between turns evicts and closes the stale pooled client."""
    provider = _CountingProvider(
        provider_config={
            "kind": "openai",
            "base_url": "https://api.openai.com/v1",
            "headers": {"X-Team": "one"},
        }
    )
    router, _, _ = _make_router(provider)

    router.default_client()
    first_raw = provider.clients[0]

    provider._provider_config["headers"] = {"X-Team": "two"}  # type: ignore[attr-defined]
    router.new_turn()
    router.default_client()

    assert provider.build_calls == 2
    assert first_raw.closed
    assert provider.clients[-1] is not first_raw


def test_model_router_rebuilds_pooled_client_with_real_provider_on_key_rotation(
    monkeypatch: Any,
) -> None:
    """End-to-end check with OpenAICompatProvider: rotating env key swaps the live client."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-old")
    provider = OpenAICompatProvider(
        kind="openai",
        provider_config={
            "kind": "openai",
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://api.openai.com/v1",
        },
    )
    router, _, _ = _make_router(provider)

    c1 = router.default_client()
    raw1 = c1._inner  # type: ignore[attr-defined]
    assert raw1.api_key == "sk-env-old"

    router.new_turn()
    c2 = router.default_client()
    assert c2._inner is raw1  # type: ignore[attr-defined]

    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-new")
    router.new_turn()
    c3 = router.default_client()
    raw3 = c3._inner  # type: ignore[attr-defined]
    assert raw3 is not raw1
    assert raw3.api_key == "sk-env-new"
    assert raw1._http.is_closed

    router.close()
    assert raw3._http.is_closed
    assert router._client_pool._entries == {}  # type: ignore[attr-defined]


def test_model_router_close_closes_all_pooled_clients_and_clears_sticky() -> None:
    """ModelRouter.close() closes default and routed pooled clients and allows a rebuild."""
    provider = _CountingProvider()
    router, _, _ = _make_router(
        provider,
        extra_models=("gpt-4o",),
        capabilities={Capability.CODING: ["gpt-4o"]},
    )
    router.default_client()
    router.select(Capability.CODING)
    assert all(not client.closed for client in provider.clients)

    router.close()

    assert all(client.closed for client in provider.clients)
    assert router._client_pool._entries == {}  # type: ignore[attr-defined]
    assert router._sticky == {}  # type: ignore[attr-defined]

    router.select(Capability.CODING)
    assert provider.build_calls == 3
    assert not provider.clients[-1].closed


def test_closing_default_resilient_client_removes_closed_entry_from_pool() -> None:
    """Closing the default routed wrapper closes its pooled raw client and forgets it."""
    provider = _CountingProvider()
    router, _, _ = _make_router(provider)

    default = router.default_client()
    raw = provider.clients[0]
    assert router._client_pool._entries  # type: ignore[attr-defined]

    default.close()

    assert raw.closed
    assert router._client_pool._entries == {}  # type: ignore[attr-defined]
    rebuilt = router.default_client()
    assert provider.build_calls == 2
    assert rebuilt.model == "gpt-4o-mini"
    assert not provider.clients[-1].closed


def test_closing_routed_resilient_client_removes_primary_and_fallbacks_from_pool() -> None:
    """Closing a routed wrapper closes its fallback chain and removes each pooled entry."""
    provider = _CountingProvider()
    router, _, _ = _make_router(
        provider,
        extra_models=("gpt-4o",),
        capabilities={Capability.CODING: ["gpt-4o", "gpt-4o-mini"]},
    )
    routed = router.select(Capability.CODING)
    assert len(provider.clients) == 2
    assert len(router._client_pool._entries) == 2  # type: ignore[attr-defined]

    routed.client.close()

    assert all(client.closed for client in provider.clients)
    assert router._client_pool._entries == {}  # type: ignore[attr-defined]
