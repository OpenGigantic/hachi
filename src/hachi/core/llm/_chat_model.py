"""Which model a chat uses, as far as the settings tell."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from hachi.core.config import retarget_routing_candidates
from hachi.core.llm._routing import (
    Capability,
    ModelRegistry,
    ModelRouter,
    NoRouteError,
    RoutingPolicy,
)
from hachi.core.llm._routing.router import CLIENT_ERRORS
from hachi.core.providers import ProviderRegistry
from hachi.core.resilience import RetryPolicy
from hachi.core.security import create_default_secret_store

if TYPE_CHECKING:
    from hachi.core.config import ResolvedConfig


def set_chat_model(config: ResolvedConfig, model: str) -> str | None:
    """Make *model* the provider's model, also in the lists that name the one before it.

    Returns:
        A notice when chats still use another model, because a list names it first.
    """
    if config.routing is not None:
        retarget_routing_candidates(config.routing, config.provider.model, model)
    config.provider.model = model
    used = chat_model(config)
    if used == model:
        return None
    return (
        f"The [routing] section in settings.toml names {used} for chats, and that goes before "
        "the model you set. Remove it there to use the new model."
    )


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
    try:
        with suppress(NoRouteError):
            return router.select(Capability.REASONING).descriptor.id
        with suppress(NoRouteError, *CLIENT_ERRORS):
            router.default_client()
            return policy.default_model
        return config.provider.model
    finally:
        router.close()
