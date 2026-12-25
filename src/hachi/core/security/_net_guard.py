"""Outbound URL safety checks (SSRF mitigation).

A shared, dependency-light guard for any place the agent (or a user-supplied
config) can cause Hachi to make an outbound request, e.g. scheduled-task
webhook delivery. Rejects non-http(s) schemes and hosts that resolve to
private / loopback / link-local / reserved addresses (cloud metadata endpoints,
internal services, localhost, etc.).

DNS-pinning (TOCTOU mitigation)
--------------------------------
:func:`validate_outbound_url` resolves the hostname once and embeds the
validated IP set in the returned :class:`ValidationResult`. Callers that
proceed to make an HTTP connection should pin the resolved IPs to the
connection (e.g. pass them to httpx via ``transport`` or connect directly
to the pinned IP) rather than letting the HTTP library re-resolve the host
name. That second resolution is the classic DNS-rebinding window.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_ALLOWED_SCHEMES = {"http", "https"}


# RFC 6598 shared address space: what Tailscale and other overlay networks hand
# out. CPython's `is_global` *happens* to report False for this range, but only
# because of a private constant (`_IPv4Constants._public_network`); that is an
# implementation detail, not a documented guarantee. Pin the range explicitly so
# a future CPython change cannot silently reopen the hole, and so the premise is
# stated somewhere a test can assert it.
_CGNAT_V4 = ipaddress.ip_network("100.64.0.0/10")


def ip_is_public(raw_ip: str) -> bool:
    """Return True only for globally-routable addresses.

    Public and shared by both guard layers (`core.net_guard` and
    `gateway._net_guard`) so the rule has exactly one implementation. A separate
    gateway copy would drift when this predicate changes.
    """
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False

    # The negative list alone is insufficient. `is_private` is a closed
    # table (RFC1918, 127/8, 169.254/16, TEST-NETs, 240/4, …) that does NOT
    # include RFC 6598 shared address space, and those addresses also report
    # is_global=False, so every disjunct below is False for them.
    #
    # `ipv4_mapped` makes the check cover the ::ffff:100.64.0.1 form, which raw
    # ip_network membership does NOT match.
    effective = getattr(addr, "ipv4_mapped", None) or addr
    if effective.version == 4 and effective in _CGNAT_V4:
        return False

    # Requiring is_global positively closes the rest. The negative list is kept
    # deliberately: `is_global` alone would *regress* NAT64 (64:ff9b::/96),
    # which reports is_global=True but is_reserved=True and is blocked today.
    return addr.is_global and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


# Backwards-compatible alias: the function was private until the gateway needed
# to share it. Kept so any out-of-tree caller does not break.
_ip_is_public = ip_is_public


@dataclass(slots=True, frozen=True)
class ValidationResult:
    """Result of :func:`validate_outbound_url`.

    Attributes:
        ok: ``True`` when the URL passed all checks.
        reason: Human-readable explanation (``"ok"`` on success).
        resolved_ips: The set of IPs the hostname resolved to during
            validation. Empty when ``ok`` is ``False`` or when
            ``allow_private=True`` was used (no DNS check is performed
            in that case). Callers SHOULD connect to one of these IPs
            rather than re-resolving the hostname to close the
            DNS-rebinding TOCTOU window.
    """

    ok: bool
    reason: str
    resolved_ips: frozenset[str] = field(default_factory=frozenset)

    def __bool__(self) -> bool:  # lets ``if result:`` work like the old ``ok`` bool
        return self.ok

    # Keep the old 2-tuple unpacking interface so existing ``ok, reason = validate_outbound_url(…)``
    # call sites continue to work without changes.
    def __iter__(self) -> Iterator[bool | str]:
        yield self.ok
        yield self.reason


def validate_outbound_url(
    url: str,
    *,
    allow_private: bool = False,
    allow_loopback: bool = False,
) -> ValidationResult:
    """Validate an outbound URL and return a :class:`ValidationResult`.

    Rejects non-http(s) schemes (blocks ``file://``, ``gopher://`` etc.) and,
    unless ``allow_private`` is set, any host that resolves to a non-public
    address. When ``allow_loopback`` is ``True``, loopback addresses
    (``127.0.0.0/8``, ``::1``, ``localhost``) are permitted while private LAN,
    CGNAT, link-local / cloud metadata, and reserved addresses remain blocked.
    Every resolved address must satisfy the policy (defends against mixed
    public + private DNS answers).

    The ``resolved_ips`` field of the returned result carries the IPs that were
    validated. Callers that proceed to open a TCP connection SHOULD connect to one
    of these IPs directly (e.g. via an httpx custom transport) instead of letting
    the HTTP library re-resolve the hostname. That second DNS lookup is the
    DNS-rebinding TOCTOU window.
    """
    try:
        parsed = urlparse(url)
    except Exception as exc:  # pragma: no cover - urlparse rarely raises
        return ValidationResult(ok=False, reason=f"unparseable URL: {exc}")

    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        return ValidationResult(
            ok=False,
            reason=f"scheme '{parsed.scheme}' is not allowed (use http or https)",
        )

    host = parsed.hostname
    if not host:
        return ValidationResult(ok=False, reason="URL has no host")

    if allow_private:
        # Caller opted in to private/internal destinations; skip IP check.
        # We still don't resolve here. Unknown IPs aren't pinned, which is
        # intentional: the caller is already in a controlled network context.
        return ValidationResult(ok=True, reason="ok")

    lowered = host.lower()
    if not allow_loopback and lowered in {"localhost", "localhost.localdomain"}:
        return ValidationResult(ok=False, reason="localhost is not allowed")

    try:
        infos = socket.getaddrinfo(host, parsed.port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, OSError) as exc:
        return ValidationResult(ok=False, reason=f"DNS resolution failed: {exc}")

    # info[4] is the sockaddr tuple; index 0 is always the IP address string.
    # Explicitly cast to str so mypy sees a homogeneous set[str] (the union type
    # from getaddrinfo's overloads includes int for IPv6 scope-id in position 3,
    # but position 0 is always the address string).
    addresses: set[str] = {str(info[4][0]) for info in infos}
    if not addresses:
        return ValidationResult(ok=False, reason="host did not resolve to any address")

    disallowed = _first_disallowed_ip(addresses, allow_loopback=allow_loopback)
    if disallowed is not None:
        return ValidationResult(
            ok=False,
            reason=f"host resolves to a non-public address ({disallowed})",
        )

    return ValidationResult(ok=True, reason="ok", resolved_ips=frozenset(addresses))


def _first_disallowed_ip(addresses: set[str], *, allow_loopback: bool) -> str | None:
    """Return the first address in *addresses* rejected by outbound policy, or ``None``."""
    for addr in addresses:
        if _ip_is_public(addr):
            continue
        if allow_loopback and _ip_is_loopback(addr):
            continue
        return addr
    return None


def _ip_is_loopback(raw_ip: str) -> bool:
    """Return True when *raw_ip* is a loopback address."""
    try:
        return ipaddress.ip_address(raw_ip).is_loopback
    except ValueError:
        return False


def _sort_resolved_ips(resolved_ips: frozenset[str]) -> list[str]:
    """Order validated IPs deterministically with IPv4 before IPv6."""

    def _key(raw_ip: str) -> tuple[int, str]:
        try:
            addr = ipaddress.ip_address(raw_ip)
            return (addr.version, str(addr))
        except ValueError:
            return (99, raw_ip)

    return sorted(resolved_ips, key=_key)


def pin_url_candidates(
    url: str,
    net_result: ValidationResult | None,
    headers: Mapping[str, str] | None = None,
) -> list[tuple[str, dict[str, str], dict[str, str]]]:
    """Return deterministic ``(url, headers, extensions)`` targets pinned to validated IPs.

    IPv4 addresses are ordered before IPv6 so dual-stack hosts like ``localhost``
    do not fluctuate with hash randomization. Sets ``Host`` (including any
    non-default port) for virtual hosting and ``sni_hostname`` for TLS checks
    against the original hostname (BB-190, BB-343).
    """
    base_headers = dict(headers) if headers else {}
    if net_result is None or not net_result.resolved_ips:
        return [(url, base_headers, {})]

    parsed = urlparse(url)
    hostname = parsed.hostname or ""
    port = parsed.port
    default_port = 443 if parsed.scheme.lower() == "https" else 80
    host_header = f"[{hostname}]" if ":" in hostname else hostname
    if host_header and port is not None and port != default_port:
        host_header = f"{host_header}:{port}"
    has_host = "host" in {k.lower() for k in base_headers}
    extensions = {"sni_hostname": hostname} if hostname else {}

    candidates: list[tuple[str, dict[str, str], dict[str, str]]] = []
    for pinned_ip in _sort_resolved_ips(net_result.resolved_ips):
        ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
        netloc = f"{ip_host}:{port}" if port is not None else ip_host
        out_headers = dict(base_headers)
        if not has_host and host_header:
            out_headers["Host"] = host_header
        candidates.append((parsed._replace(netloc=netloc).geturl(), out_headers, dict(extensions)))
    return candidates


def pin_url_to_resolved_ip(
    url: str,
    net_result: ValidationResult | None,
    headers: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, str], dict[str, str]]:
    """Return the first deterministic ``(url, headers, extensions)`` pinned target."""
    return pin_url_candidates(url, net_result, headers)[0]


def fetch_pinned_bytes(
    url: str,
    net_result: ValidationResult | None,
    *,
    timeout: float = 30.0,
) -> bytes:
    """Download *url* over a pinned-IP HTTP GET with redirects disabled (BB-367)."""
    import httpx

    candidates = pin_url_candidates(url, net_result)
    last_exc: httpx.ConnectError | httpx.ConnectTimeout | None = None
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:
        for connect_url, headers, extensions in candidates:
            try:
                if headers or extensions:
                    response = client.get(connect_url, headers=headers, extensions=extensions)
                else:
                    response = client.get(connect_url)
                response.raise_for_status()
                return response.content
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise httpx.ConnectError(f"no validated IP candidates for {url}")
