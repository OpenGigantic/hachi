"""Credential-aware HTTP client pool for ModelRouter (BB-1458, BB-634)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING

from hachi.core.llm._client import close_llm_client
from hachi.core.llm._provider_credentials import resolve_provider_credentials

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.llm._client import BaseLLMClient
    from hachi.core.security import SecretStore

logger = logging.getLogger(__name__)

PoolKey = tuple[str, str, int | None, float | None]


def credential_fingerprint(provider_name: str, provider: object) -> str:
    """Hash provider endpoint and credential identity without storing raw secrets."""
    raw_cfg = getattr(provider, "_provider_config", None)
    cfg: Mapping[str, object] = raw_cfg if isinstance(raw_cfg, Mapping) else {}
    secret_store: SecretStore | None = getattr(provider, "_secret_store", None)
    kind = str(cfg.get("kind") or provider_name).lower()
    provider_cfg = dict(cfg)
    provider_cfg["kind"] = kind
    if not provider_cfg.get("base_url"):
        provider_base = getattr(provider, "base_url", None)
        if isinstance(provider_base, str) and provider_base:
            provider_cfg["base_url"] = provider_base

    credentials = resolve_provider_credentials(provider_cfg, secret_store)
    raw_headers = cfg.get("headers")
    headers_items = (
        sorted((str(k), str(v)) for k, v in raw_headers.items())
        if isinstance(raw_headers, Mapping)
        else []
    )
    payload = json.dumps(
        {
            "provider_id": id(provider),
            "kind": kind,
            "base_url": credentials.endpoint.rstrip("/"),
            "api_key_ref": str(cfg.get("api_key_ref") or ""),
            "api_key_env": str(cfg.get("api_key_env") or ""),
            "api_key": credentials.api_key or "",
            "headers": headers_items,
            "stream_usage": bool(cfg.get("stream_usage", True)),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class RouterClientPool:
    """Persistent raw-client pool with credential-aware eviction and transport cleanup."""

    def __init__(self) -> None:
        self._entries: dict[PoolKey, tuple[str, BaseLLMClient]] = {}

    def get_or_build(
        self,
        key: PoolKey,
        provider: object,
        builder: Callable[[], BaseLLMClient],
    ) -> BaseLLMClient:
        """Return a pooled client if credentials match, or rebuild and close any stale one."""
        fingerprint = credential_fingerprint(key[0], provider)
        cached = self._entries.get(key)
        if cached is not None:
            cached_fp, cached_client = cached
            if cached_fp == fingerprint:
                return cached_client
            self._entries.pop(key, None)
            close_llm_client(cached_client)

        client = builder()
        self._entries[key] = (fingerprint, client)
        return client

    def remove(self, client: BaseLLMClient) -> None:
        """Forget *client* after its wrapper has closed it."""
        for key, (_fingerprint, cached) in list(self._entries.items()):
            if cached is client:
                self._entries.pop(key, None)

    def clear(self) -> None:
        """Close every pooled client and clear the pool."""
        clients = [client for _, client in self._entries.values()]
        self._entries.clear()
        for client in clients:
            close_llm_client(client)
