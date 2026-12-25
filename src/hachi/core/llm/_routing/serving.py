"""Which of the user's providers serves a model.

Only a provider that the settings name can receive the user's text. A key in the
environment doesn't make its provider a choice (BB-1366).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.core.llm._routing.registry import ModelRegistry

# The provider kind that speaks to each vendor in the bundled model list.
_VENDOR_KINDS = {"google": "gemini", "openai": "openai-compatible", "xai": "openai-compatible"}

# Kinds that serve models from many vendors under ``vendor/model`` ids.
_GATEWAY_KINDS = frozenset({"groq", "ollama", "openai-compatible", "openrouter", "together"})


@dataclass(frozen=True, slots=True)
class ConfiguredProvider:
    """A provider from ``[provider]`` or ``[providers]``.

    Attributes:
        name: The provider's own name, which no other configured provider has.
        kind: The provider kind, such as ``"ollama"``.
        models: The models that its settings list, in ``model`` and ``allowed_models``.
    """

    name: str
    kind: str
    models: tuple[str, ...] = ()


def find_serving_provider(
    model: str,
    configured: Sequence[ConfiguredProvider],
    registry: ModelRegistry,
    vendor: str | None = None,
) -> ConfiguredProvider | None:
    """Return the configured provider that serves *model*, or None when none does.

    Chats and background calls both ask here, so a model's text goes to one company (BB-592).

    A provider that lists the model wins, whatever the model is called: a local server can
    offer ``gpt-oss:20b``, and a proxy can offer ``claude-haiku-4-5``. Otherwise the model
    goes to the first provider of its vendor's kind.

    Args:
        model: The model id.
        configured: The user's providers, with ``[provider]`` first.
        registry: Knows the vendor, or the name of the provider, of each model in it.
        vendor: Whose model it is, for a model that the registry doesn't know. Without one,
            the model's name decides.
    """
    for provider in configured:
        if model in provider.models:
            return provider
    if not configured:
        return None
    known = registry.get(model)
    wanted = (known.provider if known else vendor) or infer_provider(
        model, default_provider=configured[0].kind
    )
    kind = _VENDOR_KINDS.get(wanted, wanted)
    named = next((provider for provider in configured if provider.name == wanted), None)
    return named or next((provider for provider in configured if provider.kind == kind), None)


def infer_provider(model_id: str, default_provider: str | None = None) -> str:
    """Guess a provider ``kind`` from a model id's naming family.

    When a non-Anthropic provider is configured (for example OpenRouter, Ollama,
    or a custom ``openai-compatible`` gateway), an undeclared model id that does
    not match a specific family must stay on *default_provider* instead of
    silently defaulting to ``"anthropic"``. On a gateway, a ``vendor/model`` id
    stays there too, whatever the vendor.
    """
    lowered = model_id.lower()
    if default_provider and _names_no_vendor(lowered, default_provider):
        return default_provider
    if lowered.startswith(("gpt-", "o1", "o1-", "o3", "o3-", "o4", "o4-")) or "openai" in lowered:
        return "openai-compatible"
    if "gemini" in lowered:
        return "gemini"
    if "grok" in lowered:
        return "openai-compatible"  # xAI's API is OpenAI-compatible
    if lowered.startswith("claude") or "anthropic" in lowered:
        return "anthropic"
    return default_provider or "anthropic"


def _names_no_vendor(model_id: str, provider: str) -> bool:
    """Return whether a lowercase model id says nothing about who else serves the model."""
    # Ollama puts a colon before a model's tag, and anyone can serve the gpt-oss models.
    is_tagged = provider == "ollama" and ":" in model_id
    is_prefixed = provider in _GATEWAY_KINDS and "/" in model_id
    return is_prefixed or is_tagged or model_id.startswith("gpt-oss")
