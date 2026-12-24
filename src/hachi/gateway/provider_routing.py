"""Keep provider settings and saved routing consistent across provider updates."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.config import (
    default_api_key_env_for,
    fill_hidden_headers,
    is_own_server,
    is_same_address,
    read_env,
    resolve_provider_model,
    retarget_routing_candidates,
)
from hachi.core.llm import Capability
from hachi.gateway.control_plane import GatewayProtocolError

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.core.config import ProviderSettings, ResolvedConfig, RoutingSettings

# The form asks for an address only for these. The others have a server of their own.
_KINDS_WITH_ENTERED_ADDRESS = frozenset({"openai-compatible", "ollama"})


def resolve_updated_model(kind: str, model: str, previous: ProviderSettings | None) -> str:
    """Return the model id for a provider update, normalizing when the kind changes."""
    return resolve_provider_model(
        kind,
        model or None,
        previous_kind=str(previous.kind) if previous is not None else None,
        previous_model=str(previous.model) if previous is not None else None,
    )


def leave_out_model_of_one_run(model: str, saved: ProviderSettings | None) -> str:
    """Return the saved model in place of the one in ``HACHI_MODEL``, which is for one run.

    A form shows the model in force, and sends it back when somebody changes something else.

    Args:
        model: The model from the form.
        saved: The provider in the settings file, if there is one.
    """
    is_for_one_run = model != "" and model == read_env("HACHI_MODEL")
    return saved.model if saved is not None and is_for_one_run else model


def same_server(
    previous: ProviderSettings | None, kind: str, base_url: str | None
) -> ProviderSettings | None:
    """Return *previous* if it has the same kind and address, or None."""
    if previous is None or str(previous.kind).lower() != kind:
        return None
    return previous if is_same_address(kind, previous.base_url, base_url) else None


def refuse_old_address(previous: ProviderSettings | None, kind: str, base_url: str | None) -> None:
    """Stop a provider of another kind from taking over the address of the one it replaces.

    A client can send the old address along although the form no longer shows it. The key of
    the new provider would then go to the old server. Leaving the address out without a word
    isn't safe either, because the key may be meant for the server at that address.

    Args:
        previous: The saved provider, if there is one.
        kind: The kind of the new one.
        base_url: The address in the request, if it has one.

    Raises:
        GatewayProtocolError: If the address belongs to *previous* and not to *kind*.
    """
    if previous is None or not base_url or kind in _KINDS_WITH_ENTERED_ADDRESS:
        return
    old_kind = str(previous.kind).lower()
    if old_kind == kind or is_own_server(kind, base_url):
        return
    if is_same_address(old_kind, previous.base_url, base_url):
        raise GatewayProtocolError(
            f"The address {base_url} belongs to the provider you are replacing. "
            f"Leave base_url out to use the server of {kind}.",
            code="address_of_other_provider",
        )


def read_model_list(sent: Iterable[str], capability: str, config: ResolvedConfig) -> list[str]:
    """Return the models to save for *capability* from a list in the routing form.

    The model for one run is left out, unless the saved list has it too.
    """
    saved = config.routing.capabilities.get(capability, []) if config.routing else []
    names = (str(model).strip() for model in sent)
    models = (n if n in saved else leave_out_model_of_one_run(n, config.provider) for n in names)
    return [model for model in dict.fromkeys(models) if model]


def merge_provider_form(
    previous: ProviderSettings | None, form: ProviderSettings
) -> ProviderSettings:
    """Return the provider that the *form* describes, filled in from the saved one.

    Args:
        previous: The saved provider, if there is one.
        form: What the person sent, with an empty model for the default one and a
            ``HIDDEN_VALUE`` for each header that they left alone.

    Raises:
        GatewayProtocolError: If the address belongs to another provider.
    """
    kind = str(form.kind)
    refuse_old_address(previous, kind, form.base_url)
    same = same_server(previous, kind, form.base_url)
    # Switching kind must not carry the previous provider's model id (BB-232).
    return form.model_copy(
        update={
            "model": resolve_updated_model(kind, form.model, previous),
            "headers": fill_hidden_headers(form.headers, same.headers if same else {}),
            # The form doesn't show it, and it belongs to the server (BB-627).
            "stream_usage": same is None or same.stream_usage,
        }
    )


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
    if config.routing is not None:
        others = [config.provider, *(config.providers or {}).values()]
        _forget_models(config.routing, _models_of(removed) - _models_of(*others))


def _follow_named_provider(
    config: ResolvedConfig, previous: ProviderSettings, edited: ProviderSettings
) -> None:
    """Keep saved routing on models that exist after an edit of a named provider.

    Its new model takes the place of the old one, and the other models that it no longer has
    leave the lists. A model that another provider has too stays.
    """
    if config.routing is None:
        return
    others = [config.provider, *(config.providers or {}).values()]
    left = _models_of(edited, *(one for one in others if one is not previous))
    if previous.model not in left:
        retarget_routing_candidates(config.routing, previous.model, edited.model)
    _forget_models(config.routing, _models_of(previous) - left)


def _models_of(*providers: ProviderSettings) -> set[str]:
    return {model for one in providers for model in (one.model, *one.allowed_models)}


def _forget_models(routing: RoutingSettings, gone: set[str]) -> None:
    if routing.default_model in gone:
        routing.default_model = None
    routing.capabilities = {
        cap: [model for model in models if model not in gone]
        for cap, models in routing.capabilities.items()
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
        # Only the models: the retry settings and overrides are the person's own (BB-627).
        routing.default_model = model
        routing.capabilities = {cap.value: [model] for cap in Capability}
    elif previous_model and previous_model != model:
        retarget_routing_candidates(routing, previous_model, model)


def sync_routing_for_provider_update(
    config: ResolvedConfig, previous: ProviderSettings | None, edited: ProviderSettings
) -> None:
    """Sync saved routing after a named or primary provider update.

    Args:
        config: The settings, which still have the *previous* provider.
        previous: The provider before the edit, or None for a new one.
        edited: The provider after the edit.
    """
    if previous is None:
        return
    if previous is config.provider:
        _sync_routing(config, previous.kind, previous.model, edited.kind, edited.model)
    else:
        _follow_named_provider(config, previous, edited)


def sync_routing_after_provider_switch(
    config: ResolvedConfig,
    previous_kind: str,
    previous_model: str,
    kind: str,
    model: str,
) -> None:
    """Sync saved routing after a primary provider config update."""
    _sync_routing(config, previous_kind, previous_model, kind, model)
