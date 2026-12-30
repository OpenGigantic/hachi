"""Shared provider credential and endpoint resolution for LLM clients and the router pool."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.config import (
    ANTHROPIC_ADDRESS,
    default_api_key_env_for,
    read_env,
    sendable_key_variable,
)
from hachi.core.llm._anthropic_access import KeyNames, resolve_anthropic_access
from hachi.core.llm._saved_key import read_saved_key

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.security import SecretStore


@dataclass(frozen=True, slots=True)
class ProviderCredentials:
    """The API key and effective address that a provider client uses.

    Attributes:
        api_key: The resolved key, or None when the provider has no key.
        endpoint: The address the client connects to, for identity and pool fingerprints.
        anthropic_base_url: A custom Anthropic server, or None for Anthropic's own.
    """

    api_key: str | None
    endpoint: str
    anthropic_base_url: str | None = None


def resolve_provider_credentials(
    provider_config: Mapping[str, object], secret_store: SecretStore | None
) -> ProviderCredentials:
    """Resolve the API key and effective endpoint used by a provider client.

    Args:
        provider_config: The provider settings dictionary.
        secret_store: Optional credential store for saved keys.

    Returns:
        The resolved credentials and endpoint.
    """
    from hachi.core.llm._client import _OPENAI_COMPAT_PRESETS, _resolve_api_key

    kind = str(provider_config.get("kind", "anthropic")).lower()
    raw_base_url = provider_config.get("base_url")
    base_url = str(raw_base_url) if isinstance(raw_base_url, str) and raw_base_url else None
    raw_api_key_ref = provider_config.get("api_key_ref")
    api_key_ref = str(raw_api_key_ref) if raw_api_key_ref else None
    raw_api_key_env = provider_config.get("api_key_env")
    api_key_env = str(raw_api_key_env) if raw_api_key_env else None

    if kind == "anthropic":
        key, server = resolve_anthropic_access(
            KeyNames(api_key_ref, api_key_env), base_url, secret_store, _resolve_api_key
        )
        endpoint = str(server or read_env("ANTHROPIC_BASE_URL") or ANTHROPIC_ADDRESS)
        return ProviderCredentials(api_key=key, endpoint=endpoint, anthropic_base_url=server)

    api_key: str | None = None
    if api_key_ref and secret_store is not None:
        api_key = secret_store.get(api_key_ref)
    if not api_key:
        own_url = _OPENAI_COMPAT_PRESETS.get(kind, "https://api.openai.com/v1")
        owner = "openai-compatible" if kind == "openai" else kind
        effective_base = base_url or (
            read_env("OPENAI_BASE_URL") if owner == "openai-compatible" else None
        )
        same_server = not effective_base or effective_base.rstrip("/") == own_url.rstrip("/")
        effective_env = sendable_key_variable(
            default_api_key_env_for(owner),
            api_key_env,
            api_key_ref,
            is_own_address=same_server,
        )
        api_key = _resolve_api_key(effective_env) or read_saved_key(
            kind,
            effective_env,
            secret_store,
            base_url=effective_base,
            default_base_url=own_url,
        )
        if kind == "gemini" and same_server and not api_key:
            api_key = _resolve_api_key("GEMINI_API_KEY") or _resolve_api_key("GOOGLE_AI_API_KEY")

    endpoint = _effective_endpoint(kind, base_url, _OPENAI_COMPAT_PRESETS)
    return ProviderCredentials(api_key=api_key, endpoint=endpoint)


def _effective_endpoint(kind: str, base_url: str | None, presets: Mapping[str, str]) -> str:
    """Return the effective address for a non-Anthropic provider kind."""
    if kind == "ollama":
        return str(base_url or read_env("OLLAMA_HOST") or "http://127.0.0.1:11434/v1")
    if kind in ("openai", "openai-compatible"):
        return str(base_url or read_env("OPENAI_BASE_URL") or "https://api.openai.com/v1")
    if kind in presets:
        return str(base_url or presets[kind])
    return str(base_url or "")
