"""Universal REST adapter.

This module provides the UniversalRestAdapter, which takes API definitions
parsed from .og files (`::api` blocks) and dynamically generates native Python
functions that execute the HTTP requests using `httpx`.

These dynamic functions are registered directly into the agent's ToolRegistry.
"""

import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from hachi.core.agent import ToolRegistry
from hachi.core.config import read_env
from hachi.core.errors import HachiError
from hachi.core.security import (
    CredentialVault,
    ValidationResult,
    guard_untrusted,
    outbound_redaction_disabled,
    redact_secrets,
)
from hachi.core.security import validate_outbound_url as _net_guard_validate
from hachi.og_engine.parser import OGNode

# Safety cap so a verbose REST response can't flood the agent's context. Tools
# that need a tight result should declare `fields=` in their ::api block instead.
_MAX_REST_RESPONSE_CHARS = 6_000


def _redact_mapping_secrets(
    mapping: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, int]:
    """Redact provider-secret-pattern values (sk-ant-, AKIA, ghp_, …) from a params/json dict.

    REST auth is injected via vault-interpolated *headers*, never via these request
    kwargs, so this only strips a credential the agent accidentally placed in a query
    param or body, and it never breaks a legitimate call. Returns ``(mapping, count)``.

    The opt-out (``HACHI_ALLOW_OUTBOUND_SECRETS``) is the shared outbound policy.
    """
    if mapping is None or outbound_redaction_disabled():
        return mapping, 0
    total = 0
    redacted: dict[str, Any] = {}
    for key, value in mapping.items():
        if isinstance(value, str):
            safe, count = redact_secrets(value)
            redacted[key] = safe
            total += count
        else:
            redacted[key] = value
    return redacted, total


def _truncate_rest_response(text: str, limit: int = _MAX_REST_RESPONSE_CHARS) -> str:
    """Cap an over-long REST response, telling the model how to get a tighter one."""
    if len(text) <= limit:
        return text
    dropped = len(text) - limit
    # prose: off
    return (
        f"{text[:limit]}\n\n... [truncated {dropped} chars — add a `fields=` directive "
        "to this skill's ::api block to return only the keys you need]"
    )
    # prose: on


def _project_fields(data: dict[str, Any], wanted: list[str]) -> dict[str, Any]:
    """Project top-level and dotted-path keys (e.g. ``info.version``) from *data*."""
    projected: dict[str, Any] = {}
    for field_path in wanted:
        parts = [part.strip() for part in field_path.split(".") if part.strip()]
        if not parts:
            continue
        cur: Any = data
        found = True
        for part in parts:
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                found = False
                break
        if not found:
            continue
        target = projected
        for part in parts[:-1]:
            existing = target.get(part)
            if not isinstance(existing, dict):
                existing = {}
                target[part] = existing
            target = existing
        target[parts[-1]] = cur
    return projected


_USER_AGENT = "Hachi-Omni-Orchestrator/1.0 (https://github.com/OpenGigantic/hachi)"
_HOST_ROUTING_HEADERS = frozenset({"host", "x-forwarded-host", "forwarded"})
_SECRET_HEADERS = frozenset({"authorization", "x-api-key", "api-key", "x-auth-token"})
_VAULT_PLACEHOLDER = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def _tool_schema(tool_name: str, api_def: dict[str, str], node_name: str) -> dict[str, Any]:
    """Build the tool schema the model sees for one ``::api`` definition."""
    method = api_def.get("method", "GET").upper()
    endpoint = api_def.get("endpoint", "")
    base_desc = api_def.get("description", f"Execute {method} request to {endpoint}")

    # Force the LLM to read the .og behavioral instructions
    # before blindly calling the raw REST endpoint.
    description = (
        f"{base_desc}\n\nIMPORTANT: You MUST call `load_skill('{node_name}')` BEFORE using "
        "this tool to understand its required context and safety assertions!"
    )

    # Parse schema into proper LLM properties
    raw_schema = {}
    if "schema" in api_def:
        # Parsing the .og file already rejected invalid schema JSON.
        raw_schema = json.loads(api_def["schema"])

    properties = {}
    required_fields = []
    for k, v in raw_schema.items():
        if isinstance(v, str):
            properties[k] = {"type": v, "description": f"Parameter: {k}"}
            required_fields.append(k)
        elif isinstance(v, dict):
            properties[k] = v  # Assume it's already a proper JSON Schema dict
            required_fields.append(k)

    return {
        "name": tool_name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": required_fields,
        },
    }


def _fill_path_params(endpoint: str, kwargs: dict[str, object]) -> str:
    """Replace each ``{name}`` path parameter in *endpoint* with its argument."""
    url = endpoint
    for k, v in kwargs.items():
        if f"{{{k}}}" in url:
            url = url.replace(f"{{{k}}}", str(v))
    return url


def _with_default_headers(headers: dict[str, Any]) -> dict[str, Any]:
    """Return *headers* plus a User-Agent and an Accept header unless they are set."""
    # Inject standard bot headers to prevent 403 blocks
    # from public APIs (like Wikipedia, CoinGecko, ipapi) that reject default
    # python-httpx agents.
    header_keys = {k.lower() for k in headers}
    defaults = {}
    if "user-agent" not in header_keys:
        defaults["User-Agent"] = _USER_AGENT
    if "accept" not in header_keys:
        defaults["Accept"] = "application/json, text/plain, */*"
    return {**headers, **defaults}


def _split_payload(
    kwargs: dict[str, object], endpoint: str, method: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Split the arguments that aren't path parameters into query params or a JSON body."""
    query: dict[str, Any] = {}
    body: dict[str, Any] = {}

    # Separate body payload vs query params based on HTTP method
    # Path params were already injected into the URL
    for k, v in kwargs.items():
        if f"{{{k}}}" not in endpoint:
            if method in ("GET", "DELETE"):
                query[k] = v
            else:
                body[k] = v

    # Clean up empty payloads
    return (query or None), (body or None)


def _pin_to_resolved_ip(
    url: str, net_result: ValidationResult | None, headers: Mapping[str, Any]
) -> tuple[str, Mapping[str, Any], dict[str, str]]:
    """Return the URL, headers, and request extensions pinned to the IP validated for *url*.

    DNS pinning: the request goes to an IP that validation resolved, instead of
    letting httpx resolve the hostname again, which closes the DNS-rebinding
    window. A Host header names the original host for virtual hosting, and the
    ``sni_hostname`` extension names it for TLS, so the certificate is checked
    against the host rather than the IP (BB-190).
    """
    if net_result is None or not net_result.resolved_ips:
        return url, headers, {}
    parsed = urlparse(url)
    pinned_ip = next(iter(net_result.resolved_ips))
    # Format IPv6 addresses with brackets as required by RFC 2732.
    ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    # Keep a literal Host header the ::api definition sets; otherwise add one.
    if "host" not in {k.lower() for k in headers}:
        headers = {**headers, "Host": parsed.hostname or ""}
    port = parsed.port
    netloc = f"{ip_host}:{port}" if port else ip_host
    extensions = {"sni_hostname": parsed.hostname} if parsed.hostname else {}
    return parsed._replace(netloc=netloc).geturl(), headers, extensions


def _render_response(response: httpx.Response, url: str, fields: str | None) -> str:
    """Turn a successful response into the tool result, wrapped as untrusted data."""
    try:
        data = response.json()
    except json.JSONDecodeError:
        text = _truncate_rest_response(response.text)
        guarded, _flagged = guard_untrusted(text, source=url)
        return guarded

    # Optional .og field projection: an ::api block may declare
    # `fields=a, b.c` to return only those keys/nested paths, keeping
    # tool output (and token cost) tight. Falls back to the full
    # response, then a generic size cap as a last resort.
    if fields and isinstance(data, dict):
        wanted = [f.strip() for f in fields.split(",") if f.strip()]
        projected = _project_fields(data, wanted)
        if projected:
            data = projected

    result = _truncate_rest_response(json.dumps(data, indent=2))
    # Spotlight third-party API responses: if the payload carries a
    # prompt-injection, wrap it so the model treats it as data only.
    guarded, _flagged = guard_untrusted(result, source=url)
    return guarded


def _unencrypted_to_remote(url: str) -> bool:
    """Return whether a request to ``url`` would cross the network unencrypted.

    HTTPS is encrypted, and plain HTTP to ``localhost`` or a loopback address never
    leaves the machine. A URL that doesn't parse returns False here, because the
    outbound policy rejects it before any request is made.
    """
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme == "https" or host == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


class _HeaderRefusedError(HachiError):
    """A header asks for a secret the outbound policy or the vault won't supply."""


@dataclass(frozen=True, slots=True)
class _RestRequest:
    """One outbound request, after the URL has passed the outbound policy."""

    method: str
    url: str
    headers: Mapping[str, Any]
    params: Mapping[str, Any] | None
    body: Mapping[str, Any] | None


def _send_pinned(
    request: _RestRequest, net_result: ValidationResult | None, fields: str | None
) -> str:
    """Send *request* to the validated IP and return the tool result or the error."""
    try:
        connect_url, headers, extensions = _pin_to_resolved_ip(
            request.url, net_result, request.headers
        )

        # follow_redirects=False is explicit: a 3xx to an internal host is a
        # classic SSRF bypass of the public-host check. DNS-rebinding
        # TOCTOU is closed by connecting to the pinned IP.
        with httpx.Client(timeout=15.0, follow_redirects=False) as client:
            response = client.request(
                method=request.method,
                url=connect_url,
                headers=headers,
                params=request.params,
                json=request.body,
                extensions=extensions,
            )
            response.raise_for_status()
            return _render_response(response, request.url, fields)

    except httpx.HTTPStatusError as exc:
        return f"HTTP Error {exc.response.status_code}: {exc.response.text}"
    except httpx.RequestError as exc:
        return f"Request Error: {exc!s}"
    except Exception as exc:  # noqa: BLE001 - the tool reports the failure to the model
        return f"Unexpected Error: {exc!s}"


class UniversalRestAdapter:
    """Generate native Python tools from .og ::api blocks and register them as tools.

    The ToolRegistry offers them to the model.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        vault: CredentialVault | None = None,
        allowed_hosts: list[str] | None = None,
    ) -> None:
        self.registry = registry
        self.vault = vault
        self.allowed_hosts = allowed_hosts or self._load_allowed_hosts_from_env()
        self._allow_private_egress = read_env("HACHI_REST_ALLOW_PRIVATE", "false").lower() == "true"

    @staticmethod
    def _load_allowed_hosts_from_env() -> list[str]:
        raw = read_env("HACHI_REST_ALLOWLIST", "")
        return [entry.strip().lower() for entry in raw.split(",") if entry.strip()]

    @staticmethod
    def _host_in_allowlist(host: str, allowlist: list[str]) -> bool:
        host = host.lower()
        for item in allowlist:
            if item.startswith("*."):
                suffix = item[1:].lower()  # includes leading dot
                if host.endswith(suffix) and host != suffix[1:]:
                    return True
            elif host == item.lower():
                return True
        return False

    def _validate_outbound_url(
        self, raw_url: str
    ) -> tuple[str, None] | tuple[None, ValidationResult]:
        """Validate ``raw_url`` before sending a request.

        Delegates host/IP safety to :func:`~hachi.core.security.validate_outbound_url`
        (the one implementation of the SSRF mitigations). The REST layer applies the
        host allowlist on top.

        Args:
            raw_url: The fully-interpolated URL about to be requested.

        Returns:
            ``(error_string, None)`` when the request must not be made; return the
            error to the caller. ``(None, result)`` when the URL is safe, where
            ``result`` is the :class:`ValidationResult` that carries the pre-resolved
            IP set. Callers SHOULD use it to build a pinned connection and avoid a
            second DNS lookup (DNS-rebinding TOCTOU).
        """
        try:
            parsed = urlparse(raw_url)
        except ValueError:
            return "Invalid URL format", None

        host = parsed.hostname
        if not host:
            return "URL hostname is required", None

        host_lc = host.lower()
        # BB-53: fail CLOSED when no allowlist is configured. An empty/unset
        # HACHI_REST_ALLOWLIST means NO outbound REST host is permitted. It must
        # never be treated as "no restriction", which would fail open.
        if not self.allowed_hosts:
            return (
                f"Host '{host_lc}' is not allowed: HACHI_REST_ALLOWLIST is not configured "
                "(fails closed — configure it to permit any outbound REST host)",  # prose: ignore
                None,
            )
        if not self._host_in_allowlist(host_lc, self.allowed_hosts):
            return f"Host '{host_lc}' is not allowed by HACHI_REST_ALLOWLIST", None

        result = _net_guard_validate(raw_url, allow_private=self._allow_private_egress)
        if not result.ok:
            return str(result.reason), None

        return None, result

    def register_node_apis(self, node: OGNode) -> None:
        """Parses all API definitions in an OGNode and registers them as tools."""
        for tool_name, api_def in node.api_defs.items():
            self._register_single_api(tool_name, api_def, node.name)

    def _register_single_api(self, tool_name: str, api_def: dict[str, str], node_name: str) -> None:
        method = api_def.get("method", "GET").upper()
        endpoint = api_def.get("endpoint", "")
        llm_schema = _tool_schema(tool_name, api_def, node_name)
        raw_headers_str = api_def.get("headers", "{}")

        # The dynamic function that will be executed
        def dynamic_api_tool(**kwargs: object) -> str:
            # 1. Prepare Endpoint (replace path params if any exist in endpoint string)
            url = _fill_path_params(endpoint, kwargs)

            # 2. Prepare Headers (inject vault tokens & default headers)
            try:
                headers = self._fill_header_secrets(
                    _with_default_headers(json.loads(raw_headers_str)), url
                )
            except _HeaderRefusedError as refused:
                return str(refused)
            except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
                return f"Error parsing headers: {e}"

            # 3. Prepare Payload/Query
            params, json_payload = _split_payload(kwargs, endpoint, method)

            # Scrub accidental provider secrets from the outbound request so a key the
            # agent happened to read can't be exfiltrated to a third-party API. Vault
            # auth uses headers (above), not these kwargs, so this never strips a real
            # credential. Opt out with HACHI_ALLOW_OUTBOUND_SECRETS=true.
            params, _redacted_params = _redact_mapping_secrets(params)
            json_payload, _redacted_body = _redact_mapping_secrets(json_payload)

            # 4. Execute HTTP Request
            validation_error, net_result = self._validate_outbound_url(url)
            if validation_error:
                return f"Blocked by outbound policy: {validation_error}"

            request = _RestRequest(method, url, headers, params, json_payload)
            return _send_pinned(request, net_result, api_def.get("fields"))

        # Set the name of the function to the tool name (helps with debugging stack traces)
        dynamic_api_tool.__name__ = tool_name
        self.registry.access.declare(dynamic_api_tool, reads_only=method == "GET")

        # Register the dynamic function with the ToolRegistry under the skill's group,
        # so load_skill(node_name) lazily unlocks exactly this skill's REST tools.
        self.registry.register(llm_schema, dynamic_api_tool, group=node_name)

    def _fill_header_secrets(self, headers: dict[str, Any], url: str) -> dict[str, Any]:
        """Return *headers* with each ``{vault_key}`` replaced by the secret from the vault.

        Args:
            headers: The request headers.
            url: Where the request goes; a secret goes only over HTTPS or to a loopback host.

        Returns:
            A new headers dict with every placeholder filled.

        Raises:
            _HeaderRefusedError: A placeholder sits in a header that may not carry
                a secret, or the vault can't supply it; the message is the refusal
                to return to the model.
        """
        # Dynamic interception of vault variables like {whatsapp_api_token}
        filled: dict[str, Any] = {}
        for k, raw_value in headers.items():
            if not isinstance(raw_value, str):
                filled[k] = raw_value
                continue
            v = raw_value
            for vault_key in _VAULT_PLACEHOLDER.findall(raw_value):
                normalized_header = k.lower().strip()
                if normalized_header in _HOST_ROUTING_HEADERS:
                    raise _HeaderRefusedError(
                        f"Error: Header '{k}' is not allowed. "
                        "Host-routing headers are blocked by outbound policy."
                    )
                if normalized_header not in _SECRET_HEADERS:
                    raise _HeaderRefusedError(
                        f"Error: Secret interpolation in header '{k}' is not allowed. "
                        "Use Authorization/x-api-key style headers only."
                    )
                # BB-194: a secret must not cross the network in plain text.
                if _unencrypted_to_remote(url):
                    raise _HeaderRefusedError(
                        "Blocked by outbound policy: a request that carries a vault secret "
                        "must use https:// (plain http:// is allowed only to localhost)."
                    )
                if not self.vault:
                    raise _HeaderRefusedError(
                        "Error: No credential vault configured for secret interpolation."
                    )
                vault_val = self.vault.get_token(vault_key)
                if not vault_val:
                    raise _HeaderRefusedError(
                        f"Error: Missing secret '{vault_key}' in credential vault."
                    )
                v = v.replace(f"{{{vault_key}}}", vault_val)
            filled[k] = v
        return filled
