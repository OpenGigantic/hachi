"""Clients for model calls that run in the background, outside a turn.

Session titles, summaries of long conversations, and fact extraction send chat text to a
model without the user asking for it. They go to the provider in ``[provider]``, unless
the user names another configured model for them in ``[routing.capabilities]`` (BB-1350).
On Anthropic they use its small model, and on other providers the user's own.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field

from hachi.core.config import (
    ProviderSettings,
    ResolvedConfig,
    SettingsFileError,
    load_usable_config,
    read_env,
)
from hachi.core.errors import HachiError
from hachi.core.llm._answer_wait import limit_first_answer
from hachi.core.llm._client import (
    _OPENAI_COMPAT_PRESETS,
    AnthropicClient,
    BaseLLMClient,
    OpenAICompatibleClient,
    create_llm_client,
)
from hachi.core.llm._routing import (
    Capability,
    ConfiguredProvider,
    ModelRegistry,
    RoutingPolicy,
    find_serving_provider,
)
from hachi.core.llm._routing.router import CLIENT_ERRORS
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from hachi.core.security import create_default_secret_store

logger = logging.getLogger(__name__)

_MAX_OUTPUT_TOKENS = 4096
# The Anthropic SDK waits 10 minutes by default, which would hold up every queued job.
_ANTHROPIC_TIMEOUT_SECONDS = 30.0
# Anthropic's cheapest current model. Facts are extracted after every turn, which would
# cost 40 times as much on Opus.
_SMALL_ANTHROPIC_MODEL = "claude-haiku-5-5"

# Where a provider's address comes from when the settings leave it out.
_ADDRESS_VARIABLES = {
    "anthropic": "ANTHROPIC_BASE_URL",
    "ollama": "OLLAMA_HOST",
    "openai": "OPENAI_BASE_URL",
    "openai-compatible": "OPENAI_BASE_URL",
}
_OWN_ADDRESSES = {
    **_OPENAI_COMPAT_PRESETS,
    "ollama": "http://127.0.0.1:11434/v1",
    "openai": "https://api.openai.com/v1",
    "openai-compatible": "https://api.openai.com/v1",
}


@dataclass(frozen=True, slots=True)
class ProviderAccess:
    """A provider's address and key. Without an address, it is the vendor's own."""

    base_url: str | None
    api_key: str = field(repr=False)


class BackgroundModelError(HachiError):
    """Raised when the configured provider can't take a background call."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="llm.background_model")


def identify_provider(provider: ProviderSettings) -> str:
    """Return an id for a provider's kind and address that is safe to store with a job.

    The address can contain a password, so the id holds only a hash of it.
    """
    variable = _ADDRESS_VARIABLES.get(provider.kind)
    address = (
        provider.base_url
        or (read_env(variable) if variable else None)
        or _OWN_ADDRESSES.get(provider.kind, "")
    )
    digest = hashlib.sha256(address.rstrip("/").encode()).hexdigest()
    return f"{provider.kind}:{digest[:12]}"


def load_background_client(capability: Capability, provider_id: str = "") -> BaseLLMClient:
    """Build the client for a background call from the current settings.

    The settings are read on each call, so a job that runs after a restart, in another
    process, or after the user changed them gets the same answer as a live session.

    Args:
        capability: What the call does. ``[routing.capabilities]`` can name its model.
        provider_id: The :func:`identify_provider` id of the provider that the
            conversation used. An empty id accepts the configured provider.

    Returns:
        A new client, which the caller closes.

    Raises:
        BackgroundModelError: If the configured provider isn't the one the conversation
            used, or has no usable key, or if Hachi can't use the settings file.
    """
    try:
        config = load_usable_config()
    except SettingsFileError as exc:
        raise BackgroundModelError(f"Hachi can't use your settings file: {exc.detail}") from exc
    if provider_id and provider_id != identify_provider(config.provider):
        raise BackgroundModelError(
            f"the conversation used the provider {provider_id.partition(':')[0]!r}, and the "
            f"settings now name {config.provider.kind!r} or another address"
        )
    return _build_named_client(config, capability) or _build_client(
        config, config.provider, small_model(config.provider)
    )


def session_background_client(
    config: ResolvedConfig, capability: Capability, own: BaseLLMClient
) -> BaseLLMClient:
    """Return the client that a live session uses for *capability*.

    Args:
        config: The settings that the session started with.
        capability: What the calls do. ``[routing.capabilities]`` can name their model.
        own: The session's client for the user's own provider and model.

    Returns:
        A new client for the model that the settings name or for Anthropic's small model,
        or *own* when the calls use the user's own model.
    """
    named = _build_named_client(config, capability)
    if named is not None:
        return named
    model = small_model(config.provider)
    if model == config.provider.model:
        return own
    try:
        return _build_client(config, config.provider, model)
    except BackgroundModelError:
        return own  # A session starts without a key, and its own client says what to set.


def small_model(provider: ProviderSettings) -> str:
    """Return the model for background calls and sub-agents when the settings name none.

    Other vendors serve their own models through Anthropic's protocol, so only a user of a
    Claude model gets the small one, and only if ``allowed_models`` permits it.
    """
    is_claude = provider.kind == "anthropic" and provider.model.startswith("claude-")
    allowed = provider.allowed_models
    if is_claude and (not allowed or _SMALL_ANTHROPIC_MODEL in allowed):
        return _SMALL_ANTHROPIC_MODEL
    return provider.model


def _build_named_client(config: ResolvedConfig, capability: Capability) -> BaseLLMClient | None:
    """Build a client that asks the usable models that the settings name, one after the other."""
    names = RoutingPolicy.from_config(config).candidates(capability) if config.routing else []
    listed = (_build_listed_client(config, capability, model) for model in names)
    usable = [client for client in listed if client is not None]
    if len(usable) < 2:
        return usable[0] if usable else None
    # Each client keeps its own limits: 0 seconds changes nothing.
    once = RetryPolicy(max_attempts=1, timeout_s=0)
    first, *others = [(client, HealthRecorder("background", once)) for client in usable]
    return ResilientClient(first[0], once, first[1], others)


def _build_listed_client(
    config: ResolvedConfig, capability: Capability, model: str
) -> BaseLLMClient | None:
    """Build a client for one of the models that the settings name, or return None."""
    provider = find_provider(config, model)
    try:
        if provider is None:
            raise BackgroundModelError(
                "no configured provider serves it. Add the model to allowed_models of its "
                "provider under [providers]"
            )
        return _build_client(config, provider, model)
    except BackgroundModelError as exc:
        logger.warning(
            "routing.capabilities.%s names %r, which is not usable: %s",
            capability.value,
            model,
            exc.detail,
        )
        return None


def find_provider_access(config: ResolvedConfig, model: str, vendor: str) -> ProviderAccess | None:
    """Return the address and key that chat would use for *model*.

    Args:
        config: The user's settings.
        model: The model id, such as ``"whisper-1"``.
        vendor: Whose model it is, for a model that no provider lists.

    Returns:
        The access, or None when no configured OpenAI-compatible provider serves the model
        or that provider has no key.
    """
    provider = find_provider(config, model, vendor)
    if provider is None or provider.kind == "anthropic":
        return None
    client = _build_client(config, provider, model)
    if not isinstance(client, OpenAICompatibleClient):
        return None
    client.close()
    return ProviderAccess(client.base_url, client.api_key) if client.api_key else None


def find_provider(
    config: ResolvedConfig, model: str, vendor: str | None = None
) -> ProviderSettings | None:
    """Return the configured provider that serves *model*, or None.

    Args:
        config: The user's settings.
        model: The model id.
        vendor: Whose model it is, for a model that Hachi doesn't know.
    """
    # As ``ProviderRegistry`` names them. The user's ``model-registry.json`` can hold a name.
    settings: dict[str, ProviderSettings] = {config.provider.kind: config.provider}
    for name, entry in config.providers.items():
        settings[f"providers.{name}" if entry.kind in settings else entry.kind] = entry
    configured = [
        ConfiguredProvider(name, entry.kind, (entry.model, *entry.allowed_models))
        for name, entry in settings.items()
    ]
    models = ModelRegistry.build(config, None)
    serving = find_serving_provider(model, configured, models, vendor)
    return settings[serving.name] if serving else None


def _build_client(config: ResolvedConfig, provider: ProviderSettings, model: str) -> BaseLLMClient:
    """Build a client for *model* with the provider's own address, key, and headers."""
    try:
        client = create_llm_client(
            {**provider.model_dump(exclude_none=True), "model": model},
            secret_store=create_default_secret_store(),
            max_tokens=min(_MAX_OUTPUT_TOKENS, config.agent.max_tokens),
        )
    except CLIENT_ERRORS as exc:  # Also for an address that no client accepts (BB-591).
        raise BackgroundModelError(f"the provider {provider.kind!r} is not usable: {exc}") from exc
    if isinstance(client, AnthropicClient):
        client.client = client.client.with_options(timeout=_ANTHROPIC_TIMEOUT_SECONDS)
        # The HTTP client raises a shorter limit to its own.
        limit_first_answer(client, _ANTHROPIC_TIMEOUT_SECONDS)
    return client
