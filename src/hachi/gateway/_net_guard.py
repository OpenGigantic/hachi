"""Gateway-layer SSRF guard for user-supplied outbound URLs.

Exposes :func:`is_safe_outbound_url` as the canonical check for any gateway code
that needs to validate a user-supplied URL before making an outbound request
(provider test-connection, voice STT/TTS ``base_url`` config, etc.).

The "is this address public?" decision is **delegated** to
:func:`hachi.core.security.ip_is_public`, so the gateway guard can't drift from
the core guard. A duplicated predicate here would miss core changes, such as
rejecting CGNAT addresses. Only loopback policy is local.

``allow_loopback=True`` is used for local providers such as Ollama, where
connecting to ``http://localhost:11434`` is the expected case.

``allow_private`` mirrors the core guard's opt-in and defaults to the
``HACHI_REST_ALLOW_PRIVATE`` environment variable, so a self-hoster reaching a
tailnet (CGNAT / 100.64.0.0/10) Ollama endpoint or voice base URL keeps the same
escape hatch the channels already honor. Without it, prompting the guard for
CGNAT would silently lock out the self-hosted deployments this project targets.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from hachi.core.config import read_env
from hachi.core.security import ValidationResult, ip_is_public

_ALLOWED_SCHEMES = {"http", "https"}


def _env_allow_private() -> bool:
    """Read the documented opt-in, matching the channel senders' parsing."""
    return (read_env("HACHI_REST_ALLOW_PRIVATE") or "").strip().lower() in {"1", "true", "yes"}


def _check_resolved_ip(raw_ip: str, *, allow_loopback: bool) -> str | None:
    """Return a rejection reason if *raw_ip* violates outbound policy, else None."""
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return f"invalid resolved address ({raw_ip})"
    if addr.is_loopback:
        return None if allow_loopback else f"host resolves to a loopback address ({raw_ip})"
    if not ip_is_public(raw_ip):
        return f"host resolves to a non-public address ({raw_ip})"
    return None


def validate_gateway_outbound_url(
    url: str,
    *,
    allow_loopback: bool = False,
    allow_private: bool | None = None,
) -> ValidationResult:
    """Validate *url* for gateway outbound requests and return resolved IPs.

    Callers should pass the returned :class:`ValidationResult` to
    :func:`hachi.core.security.pin_url_to_resolved_ip` so the HTTP client
    connects to a validated IP instead of re-resolving DNS (BB-256).
    """
    if allow_private is None:
        allow_private = _env_allow_private()

    try:
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        return ValidationResult(ok=False, reason=f"unparseable URL: {exc}")
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES or not host:
        return ValidationResult(ok=False, reason="URL must use http or https with a valid host")

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, OSError) as exc:
        return ValidationResult(ok=False, reason=f"DNS resolution failed: {exc}")

    addresses: set[str] = {str(info[4][0]) for info in infos}
    if not addresses:
        return ValidationResult(ok=False, reason="host did not resolve to any address")

    if not allow_private:
        for raw_ip in addresses:
            reason = _check_resolved_ip(raw_ip, allow_loopback=allow_loopback)
            if reason is not None:
                return ValidationResult(ok=False, reason=reason)

    return ValidationResult(
        ok=True,
        reason="ok",
        resolved_ips=frozenset() if allow_private else frozenset(addresses),
    )


def is_safe_outbound_url(
    url: str,
    *,
    allow_loopback: bool = False,
    allow_private: bool | None = None,
) -> bool:
    """Return *True* when *url* is safe to send an outbound request to."""
    return validate_gateway_outbound_url(
        url, allow_loopback=allow_loopback, allow_private=allow_private
    ).ok
