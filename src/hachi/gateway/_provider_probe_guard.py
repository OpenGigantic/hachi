"""Security guard helpers for gateway provider probes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from hachi.core.config import ANTHROPIC_ADDRESS, other_anthropic_address
from hachi.core.security import ValidationResult, pin_url_candidates

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.config import ProviderSettings, ResolvedConfig


@dataclass(frozen=True, slots=True)
class ProbeTarget:
    """Normalized identity of a provider probe request."""

    name: str
    kind: str
    base_url: str


@dataclass(frozen=True, slots=True)
class PinnedGetConfig:
    """Options for a capped, IP-pinned HTTP GET request."""

    timeout: float
    headers: dict[str, str] | None = None
    limit: int = 4_000_000
    net_result: ValidationResult | None = None


def normalized_probe_base_url(kind: str, base_url: str, preset_base: Callable[[str], str]) -> str:
    """Return a canonical base URL for comparing saved vs probed endpoints."""
    normalized = base_url.strip().rstrip("/")
    if kind == "anthropic":
        return other_anthropic_address(base_url) or ANTHROPIC_ADDRESS
    if kind == "ollama":
        root = normalized or "http://localhost:11434"
        return root[:-3].rstrip("/") if root.endswith("/v1") else root
    return normalized or preset_base(kind).rstrip("/")


def find_saved_provider(config: ResolvedConfig, name: str) -> ProviderSettings | None:
    """Return the provider that is saved as *name*, where ``__primary__`` is the main one."""
    if name == "__primary__":
        return config.provider
    return (config.providers or {}).get(name)


def saved_provider_if_base_url_matches(
    config: ResolvedConfig,
    target: ProbeTarget,
    preset_base: Callable[[str], str],
) -> ProviderSettings | None:
    """Return the saved provider only when the probe targets its configured URL.

    Prevents ``POST /config/providers/probe`` from sending a saved provider's
    API key to an attacker-supplied ``base_url`` (BB-343).
    """
    ps = find_saved_provider(config, target.name)
    if ps is None:
        return None
    saved_url = normalized_probe_base_url(str(ps.kind).lower(), ps.base_url or "", preset_base)
    target_url = normalized_probe_base_url(target.kind, target.base_url, preset_base)
    return ps if saved_url == target_url else None


def resolve_saved_key_for_probe(
    target: ProbeTarget,
    *,
    load_config: Callable[[], ResolvedConfig],
    preset_base: Callable[[str], str],
    resolve_key: Callable[[ProviderSettings], str | None],
) -> str | None:
    """Resolve the saved provider's API key only when probing its configured URL."""
    if not target.name:
        return None
    saved = saved_provider_if_base_url_matches(load_config(), target, preset_base)
    return resolve_key(saved) if saved is not None else None


def pinned_get_capped(
    url: str,
    options: PinnedGetConfig,
    *,
    client_cls: type[httpx.Client] = httpx.Client,
) -> tuple[int, bytes]:
    """GET *url* pinned to validated IPs and return status + at most *limit* bytes."""
    candidates = pin_url_candidates(url, options.net_result, options.headers)
    last_exc: httpx.ConnectError | httpx.ConnectTimeout | None = None
    with client_cls(timeout=options.timeout, follow_redirects=False) as client:
        for pinned_url, pinned_headers, extensions in candidates:
            body = bytearray()
            try:
                with client.stream(
                    "GET", pinned_url, headers=pinned_headers, extensions=extensions
                ) as response:
                    if options.limit:
                        for chunk in response.iter_bytes():
                            body += chunk
                            if len(body) >= options.limit:
                                break
                    return response.status_code, bytes(body[: options.limit])
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise httpx.ConnectError(f"no validated IP candidates for {url}")
