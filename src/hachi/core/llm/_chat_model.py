"""Which model a chat uses, as far as the settings tell."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

import httpx

from hachi.core.llm._routing import (
    Capability,
    ModelRegistry,
    ModelRouter,
    NoRouteError,
    RoutingPolicy,
)
from hachi.core.providers import ProviderRegistry
from hachi.core.resilience import RetryPolicy
from hachi.core.security import create_default_secret_store

if TYPE_CHECKING:
    from hachi.core.config import ResolvedConfig

# Without a key, or with a broken address, no client can be built for a model.
_NOT_USABLE = (NoRouteError, ValueError, httpx.InvalidURL)


def chat_model(config: ResolvedConfig) -> str:
    """Return the model that a chat asks first.

    A ``ModelRouter`` decides, as in a chat, and it looks up the keys of the providers. Without
    a route, a chat uses the default model, and then the model in ``[provider]``. A chat also
    skips a provider that doesn't answer, which settings can't tell. A message about code, a
    summary, or a very long message can have a list and a model of its own.
    """
    providers = ProviderRegistry.from_config(config, create_default_secret_store())
    models = ModelRegistry.build(config, providers)
    policy = RoutingPolicy.from_config(config).derive_auto_policy(models)
    router = ModelRouter(models, policy, providers, RetryPolicy.from_config(config))
    with suppress(*_NOT_USABLE):
        return router.select(Capability.REASONING).descriptor.id
    with suppress(*_NOT_USABLE):
        router.default_client()
        return policy.default_model
    return config.provider.model
