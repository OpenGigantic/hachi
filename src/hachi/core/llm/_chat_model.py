"""Which model a chat uses, as far as the settings tell."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.llm._background import find_provider
from hachi.core.llm._routing import Capability, ModelRegistry, RoutingPolicy

if TYPE_CHECKING:
    from hachi.core.config import ResolvedConfig


def chat_model(config: ResolvedConfig) -> str:
    """Return the model that a chat asks first.

    ``ModelRouter`` decides in the same order when the chat runs: the list for chats, then the
    default model, then the model in ``[provider]``. A model that no configured provider serves
    is skipped. The router also skips a provider that doesn't answer, which settings can't tell.
    """
    policy = RoutingPolicy.from_config(config)
    known = ModelRegistry.build(config, None)
    for model in (*policy.candidates(Capability.REASONING), policy.default_model):
        listed = known.get(model)
        if find_provider(config, model, listed.provider if listed else None) is not None:
            return model
    return config.provider.model
