"""Make the lists of models in ``[routing]`` follow a change of the provider or its model."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.config._settings import ResolvedConfig, RoutingSettings


def retarget_routing_candidates(routing: RoutingSettings, previous_model: str, model: str) -> None:
    """Replace *previous_model* in saved routing candidates after a model change.

    A list that already names *model* keeps only the first of the two places.
    """
    if routing.default_model == previous_model:
        routing.default_model = model
    routing.capabilities = {
        cap: list(dict.fromkeys(model if name == previous_model else name for name in models))
        for cap, models in (routing.capabilities or {}).items()
    }


def follow_provider(config: ResolvedConfig, previous_kind: str, previous_model: str) -> None:
    """Make chats use the model that setup saved in ``[provider]``.

    A provider of another kind may not have the models in the lists, so they are cleared.
    """
    routing = config.routing
    if routing is None:
        return
    if config.provider.kind != previous_kind:
        routing.default_model = None
        routing.capabilities = {}
    else:
        retarget_routing_candidates(routing, previous_model, config.provider.model)
