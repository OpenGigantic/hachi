"""Keep provider settings and saved routing consistent across provider updates."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.config import (
    RoutingSettings,
    default_api_key_env_for,
    is_same_address,
    read_env,
    resolve_provider_model,
    retarget_routing_candidates,
)
from hachi.core.llm import Capability

if TYPE_CHECKING:
    from hachi.core.config import ProviderSettings, ResolvedConfig

# What the provider form gets to see instead of a header's value.
HIDDEN_VALUE = "***"


def resolve_updated_model(kind: str, model: str, previous: ProviderSettings | None) -> str:
    """Return the model id for a provider update, normalizing when the kind changes."""
    return resolve_provider_model(
        kind,
        model or None,
        previous_kind=str(previous.kind) if previous is not None else None,
        previous_model=str(previous.model) if previous is not None else None,
    )


def fill_hidden_headers(headers: dict[str, str], saved: ProviderSettings | None) -> dict[str, str]:
    """Return *headers* with the saved value in place of each ``HIDDEN_VALUE``.

    Args:
        headers: The headers from the provider form, which doesn't get to see saved values.
        saved: The provider with the values, or None when the headers go to another server.
            A hidden header is then left out, because its value belongs to the old one.
    """
    known = saved.headers if saved is not None else {}
    return {
        name: known[name] if value == HIDDEN_VALUE else value
        for name, value in headers.items()
        if value != HIDDEN_VALUE or name in known
    }


def same_server(
    previous: ProviderSettings | None, kind: str, base_url: str | None
) -> ProviderSettings | None:
    """Return *previous* if it has the same kind and address, or None."""
    if previous is None or str(previous.kind).lower() != kind:
        return None
    return previous if is_same_address(kind, previous.base_url, base_url) else None


def carry_provider_key_fields(
    ps: ProviderSettings,
    *,
    api_key_ref: str | None,
    fallback_env: str | None,
    previous: ProviderSettings | None,
    kind: str,
) -> None:
    """Assign key refs for an updated provider, keeping old ones only for the same server.

    A key belongs to the kind and address it was entered for (BB-335).
    """
    if api_key_ref is not None:
        ps.api_key_ref = api_key_ref
        if fallback_env is not None:
            ps.api_key_env = fallback_env
    elif previous is None:
        return
    elif str(previous.kind).lower() == kind:
        if not is_same_address(kind, previous.base_url, ps.base_url):
            return
        ps.api_key_ref = previous.api_key_ref
        ps.api_key_env = previous.api_key_env
    elif is_same_address(kind, ps.base_url, None):
        default_env = default_api_key_env_for(kind)
        if default_env and read_env(default_env):
            ps.api_key_env = default_env


def forget_models_of(removed: ProviderSettings, config: ResolvedConfig) -> None:
    """Take the models of a *removed* provider out of saved routing, unless another has them."""
    if config.routing is None:
        return
    others = [config.provider, *(config.providers or {}).values()]
    left = {model for provider in others for model in (provider.model, *provider.allowed_models)}
    gone = {removed.model, *removed.allowed_models} - left
    if config.routing.default_model in gone:
        config.routing.default_model = None
    config.routing.capabilities = {
        cap: [model for model in models if model not in gone]
        for cap, models in config.routing.capabilities.items()
    }


def _sync_routing(
    config: ResolvedConfig,
    previous_kind: str | None,
    previous_model: str | None,
    kind: str,
    model: str,
) -> None:
    """Apply a kind/model change to saved routing without affecting unrelated models."""
    routing = getattr(config, "routing", None)
    if routing is None or previous_kind is None:
        return
    if previous_kind.strip().lower() != kind.strip().lower():
        config.routing = RoutingSettings(
            default_model=model,
            capabilities={cap.value: [model] for cap in Capability},
        )
    elif previous_model and previous_model != model:
        retarget_routing_candidates(routing, previous_model, model)


def sync_routing_for_provider_update(
    config: ResolvedConfig,
    previous: ProviderSettings | None,
    kind: str,
    model: str,
) -> None:
    """Sync saved routing after a named or primary provider update."""
    _sync_routing(
        config,
        str(previous.kind) if previous is not None else None,
        str(previous.model) if previous is not None else None,
        kind,
        model,
    )


def sync_routing_after_provider_switch(
    config: ResolvedConfig,
    previous_kind: str,
    previous_model: str,
    kind: str,
    model: str,
) -> None:
    """Sync saved routing after a primary provider config update."""
    _sync_routing(config, previous_kind, previous_model, kind, model)
