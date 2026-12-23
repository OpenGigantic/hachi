"""Provider admin: pure config-layer functions for multi-provider management.

Exposed via GatewayControlPlane injected handlers; called by FastAPI routes.
All persistence goes through load_effective_config / write_global_config (no
direct file I/O here).  Secrets are stored via CredentialVault, never in the
config file.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any, get_args

import httpx

from hachi.core.config import (
    ProviderKind,
    ProviderSettings,
    RoutingSettings,
    default_api_key_env_for,
    load_effective_config,
    read_env,
    write_global_config,
)
from hachi.core.llm import BUNDLED_MODEL_DEFAULTS, Capability, RoutingPolicy
from hachi.core.security import CredentialVault, ValidationResult, create_default_secret_store
from hachi.gateway._anthropic_server import locate_models, read_vendor_key
from hachi.gateway._net_guard import validate_gateway_outbound_url
from hachi.gateway._provider_probe_guard import (
    PinnedGetConfig,
    ProbeTarget,
    pinned_get_capped,
    resolve_saved_key_for_probe,
    saved_provider_if_base_url_matches,
)
from hachi.gateway.provider_routing import (
    HIDDEN_VALUE,
    carry_provider_key_fields,
    fill_hidden_headers,
    forget_models_of,
    resolve_updated_model,
    same_server,
    sync_routing_for_provider_update,
)

logger = logging.getLogger(__name__)

# Lock protecting all load→mutate→write critical sections to prevent lost-update
# races between concurrent callers (e.g. two simultaneous PUT /config/providers).
_CONFIG_LOCK = threading.Lock()

# All valid provider kinds (derived from the Literal type so settings.py stays canonical)
_VALID_KINDS: frozenset[str] = frozenset(get_args(ProviderKind))

# Capability → human-friendly UI label
CAPABILITY_LABELS: dict[str, str] = {
    Capability.REASONING: "Chat / reasoning",
    Capability.CODING: "Code",
    Capability.VISION: "Image analysis",
    Capability.TITLE_GENERATION: "Conversation titles",
    Capability.COMPACTION: "Memory compaction",
    Capability.SUMMARIZATION: "Summarize",
    Capability.LONG_CONTEXT: "Long context",
    Capability.SPEECH_TO_TEXT: "Speech to text",
    Capability.TEXT_TO_SPEECH: "Text to speech",
    Capability.WEB_SEARCH: "Web search",
    Capability.EMBEDDINGS: "Embeddings",
    Capability.REALTIME: "Realtime",
}

# Ordered list so the UI always renders capabilities in the same order
CAPABILITY_ORDER: list[str] = list(CAPABILITY_LABELS.keys())


def _mask_provider(name: str, ps: ProviderSettings) -> dict[str, Any]:
    """Serialize a ProviderSettings to a safe dict with secrets masked.

    Header keys are preserved (they are not sensitive) but all header *values*
    are replaced with ``"***"``, because values may contain Authorization tokens or
    other credentials that must never be echoed back to the client.
    """
    masked_headers = dict.fromkeys(ps.headers or {}, HIDDEN_VALUE)
    return {
        "name": name,
        "kind": ps.kind,
        "model": ps.model,
        "base_url": ps.base_url,
        "allowed_models": list(ps.allowed_models),
        "headers": masked_headers,
        "configured": bool(ps.api_key_ref or ps.api_key_env),
        # Never expose raw keys or ref strings, only the configured boolean
    }


# ---------------------------------------------------------------------------
# list_providers
# ---------------------------------------------------------------------------


def list_providers() -> dict[str, Any]:
    """Return all named providers from config, secrets masked.

    Returns:
        Dict with ``providers`` list (each entry: name, kind, model, base_url,
        allowed_models, headers, configured).
    """
    config = load_effective_config()
    items: list[dict[str, Any]] = []

    # Primary provider always present
    items.append(_mask_provider("__primary__", config.provider))

    for name, ps in (config.providers or {}).items():
        items.append(_mask_provider(name, ps))

    return {"providers": items}


# ---------------------------------------------------------------------------
# add_or_update_provider
# ---------------------------------------------------------------------------


def add_or_update_provider(name: str, spec: dict[str, Any]) -> dict[str, Any]:
    """Upsert config.providers[name].

    Args:
        name: Logical provider name (must be non-empty; ``__primary__`` updates the
              primary provider instead of the named dict).
        spec: Dict with keys: kind, model, base_url, allowed_models, headers,
              api_key (raw secret, stored in the vault and never in the config file).

    Returns:
        The masked provider entry after write.

    Raises:
        ValueError: Invalid kind or empty name.
    """
    name = name.strip()
    if not name:
        raise ValueError("provider name must be non-empty")
    if not re.match(r"^[A-Za-z0-9_-]+$", name) and name != "__primary__":
        raise ValueError("provider name must be alphanumeric/_/- only")

    kind = str(spec.get("kind") or "anthropic").strip().lower()
    if kind not in _VALID_KINDS:
        raise ValueError(
            f"provider.kind must be one of: {', '.join(sorted(_VALID_KINDS))}; got {kind!r}"
        )

    model = str(spec.get("model") or "").strip()
    base_url: str | None = str(spec.get("base_url") or "").strip() or None
    allowed_models: list[str] = [
        str(m).strip() for m in (spec.get("allowed_models") or []) if str(m).strip()
    ]
    headers: dict[str, str] = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
    raw_api_key: str = str(spec.get("api_key") or "").strip()

    with _CONFIG_LOCK:
        config = load_effective_config()
        previous = config.provider if name == "__primary__" else (config.providers or {}).get(name)

        # Determine the vault key name for this provider's secret
        vault_key = f"provider.{name}.api_key"
        api_key_ref: str | None = None

        fallback_env: str | None = None
        if raw_api_key:
            # Store secret in vault only; never write raw key to os.environ
            # (env leaks the secret to all child processes)
            vault = CredentialVault(secret_store=create_default_secret_store())
            vault.set_token(vault_key, raw_api_key)
            api_key_ref = vault_key
            # Always record the conventional env-var name as a fallback so the
            # provider still works if the vault is cleared (e.g. clean install).
            fallback_env = default_api_key_env_for(kind) or None

        # Build the new ProviderSettings. Switching kind must not carry the
        # previous provider's model id (BB-232).
        ps = ProviderSettings(
            kind=kind,
            model=resolve_updated_model(kind, model, previous),
            base_url=base_url,
            allowed_models=allowed_models,
            headers=fill_hidden_headers(headers, same_server(previous, kind, base_url)),
        )
        carry_provider_key_fields(
            ps,
            api_key_ref=api_key_ref,
            fallback_env=fallback_env,
            previous=previous,
            kind=kind,
        )

        if name == "__primary__":
            sync_routing_for_provider_update(config, previous, kind, ps.model)
            config.provider = ps
        else:
            if config.providers is None:
                config.providers = {}
            config.providers[name] = ps

        write_global_config(config)
    return _mask_provider(name, ps)


# ---------------------------------------------------------------------------
# remove_provider
# ---------------------------------------------------------------------------


def remove_provider(name: str) -> dict[str, Any]:
    """Delete a named provider from config (primary provider cannot be removed).

    Args:
        name: The provider name to remove.

    Returns:
        ``{"ok": True, "name": name}`` on success.

    Raises:
        ValueError: If name is ``__primary__`` or not found.
    """
    name = name.strip()
    if name == "__primary__":
        raise ValueError("the primary provider cannot be removed")
    if not re.match(r"^[A-Za-z0-9_-]+$", name):
        raise ValueError("provider name must be alphanumeric/_/- only")

    with _CONFIG_LOCK:
        config = load_effective_config()
        if name not in (config.providers or {}):
            raise ValueError(f"provider {name!r} not found")

        ps = config.providers.pop(name)
        forget_models_of(ps, config)

        # Best-effort vault cleanup
        vault_key = f"provider.{name}.api_key"
        try:
            vault = CredentialVault(secret_store=create_default_secret_store())
            if ps.api_key_ref == vault_key:
                vault.delete_token(vault_key)
        except Exception:
            pass

        write_global_config(config)
    return {"ok": True, "name": name}


# ---------------------------------------------------------------------------
# get_routing
# ---------------------------------------------------------------------------


def get_routing() -> dict[str, Any]:
    """Return the routing config, synthesizing defaults when [routing] is absent.

    Always returns all 12 capabilities so the UI always has a complete matrix.

    Returns:
        Dict: ``{default_model, capabilities: [{name, label, models}]}``.
    """
    config = load_effective_config()
    policy = RoutingPolicy.from_config(config)

    rows: list[dict[str, Any]] = []
    for cap_name in CAPABILITY_ORDER:
        try:
            cap = Capability(cap_name)
        except ValueError:
            continue
        models = policy.candidates(cap)
        rows.append(
            {
                "name": cap_name,
                "label": CAPABILITY_LABELS.get(cap_name, cap_name),
                "models": models,
            }
        )

    return {
        "default_model": policy.default_model,
        "capabilities": rows,
    }


# ---------------------------------------------------------------------------
# set_routing
# ---------------------------------------------------------------------------


def set_routing(default_model: str, capabilities: dict[str, list[str]]) -> dict[str, Any]:
    """Persist the routing map to [routing] config section.

    Args:
        default_model: The default / fallback model id.
        capabilities: Mapping of capability name → ordered model-id list.

    Returns:
        The new get_routing() snapshot.
    """
    with _CONFIG_LOCK:
        config = load_effective_config()

        # Validate capability keys
        valid_cap_names = {c.value for c in Capability}
        filtered: dict[str, list[str]] = {}
        for cap_name, models in (capabilities or {}).items():
            if cap_name not in valid_cap_names:
                logger.warning("set_routing: unknown capability %r, skipped", cap_name)
                continue
            names = dict.fromkeys(str(m).strip() for m in models)
            filtered[cap_name] = [name for name in names if name]

        if config.routing is None:
            config.routing = RoutingSettings()

        # The form shows the provider's model when the settings name no default (BB-548).
        default = default_model.strip() or config.routing.default_model
        config.routing.default_model = None if default == config.provider.model else default
        config.routing.capabilities = filtered

        write_global_config(config)
    return get_routing()


# ---------------------------------------------------------------------------
# list_all_models
# ---------------------------------------------------------------------------


def list_all_models() -> dict[str, Any]:
    """Return model ids available per configured provider.

    Uses allowed_models when set; otherwise falls back to BUNDLED_MODEL_DEFAULTS
    for anthropic / openai, or an empty list for unknown providers.

    Returns:
        Dict: ``{provider_name: [model_id, ...]}``.
    """
    config = load_effective_config()

    # Build bundled fallback index keyed by provider name
    bundled_by_provider: dict[str, list[str]] = {}
    for desc in BUNDLED_MODEL_DEFAULTS:
        bundled_by_provider.setdefault(desc.provider, []).append(desc.id)

    result: dict[str, list[str]] = {}

    def _models_for(name: str, ps: ProviderSettings) -> list[str]:
        if ps.allowed_models:
            return list(ps.allowed_models)
        kind = str(ps.kind).lower()
        # Bundled descriptors key OpenAI-compatible kinds as "openai" and
        # Gemini as "google" (BB-232).
        bundled_kind = {"openai-compatible": "openai", "openai": "openai", "gemini": "google"}.get(
            kind, kind
        )
        return list(bundled_by_provider.get(bundled_kind, []))

    result["__primary__"] = _models_for("__primary__", config.provider)
    for pname, ps in (config.providers or {}).items():
        result[pname] = _models_for(pname, ps)

    return result


# ---------------------------------------------------------------------------
# test_connection
# ---------------------------------------------------------------------------


def test_connection(name: str) -> dict[str, Any]:
    """Best-effort connectivity test for a configured provider.

    Uses a short timeout and never raises; returns ``{ok, detail}``.

    Args:
        name: Provider name (``__primary__`` for the primary provider).

    Returns:
        ``{"ok": bool, "detail": str}``.
    """
    config = load_effective_config()

    if name == "__primary__":
        ps = config.provider
    else:
        ps = (config.providers or {}).get(name)
        if ps is None:
            return {"ok": False, "detail": f"provider {name!r} not configured"}

    kind = str(ps.kind).lower()
    base_url = ps.base_url or ""

    try:
        if kind == "ollama":
            url = (base_url.rstrip("/") or "http://localhost:11434") + "/api/tags"
            validation = validate_gateway_outbound_url(url, allow_loopback=True)
            if not validation.ok:
                return {
                    "ok": False,
                    "detail": "blocked: base_url resolves to a private or loopback address",
                }
            status, _ = _get_capped(url, 5.0, limit=0, net_result=validation)
            return {"ok": status == 200, "detail": f"HTTP {status}"}

        elif kind == "anthropic":
            # Resolve API key
            api_key = _resolve_key(ps)
            if not api_key:
                return {"ok": False, "detail": "no API key configured"}
            url, checked = locate_models(base_url)
            anthropic_headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
            status, _ = _get_capped(url, 8.0, anthropic_headers, limit=0, net_result=checked)
            return {"ok": status == 200, "detail": f"HTTP {status}"}

        else:
            # OpenAI-compatible: GET {base_url}/models with Authorization header
            api_key = _resolve_key(ps)
            if not api_key and kind not in {"ollama"}:
                return {"ok": False, "detail": "no API key configured"}
            endpoint = (base_url or _preset_base(kind)).rstrip("/") + "/models"
            validation = validate_gateway_outbound_url(endpoint, allow_loopback=False)
            if not validation.ok:
                return {
                    "ok": False,
                    "detail": "blocked: base_url resolves to a private or loopback address",
                }
            headers: dict[str, str] = {}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            headers.update(ps.headers or {})
            status, _ = _get_capped(endpoint, 8.0, headers, limit=0, net_result=validation)
            return {"ok": status == 200, "detail": f"HTTP {status}"}

    except Exception as exc:
        return {"ok": False, "detail": str(exc)[:200]}


# ---------------------------------------------------------------------------
# probe_provider
# ---------------------------------------------------------------------------


def probe_provider(spec: dict[str, Any]) -> dict[str, Any]:
    """Probe a possibly-unsaved provider spec: connectivity AND model listing.

    Unlike :func:`test_connection` (which works on an already-saved provider by
    name), this accepts a raw spec (``{kind, base_url, api_key, headers, name}``)
    so the "Add a provider" dialog can verify a key and populate a model
    picker before anything is persisted. The browser cannot do this itself
    (CORS + keys must stay server-side), hence the gateway round-trip.

    Reuses the same model-listing endpoints as ``test_connection`` and parses the
    response body into a sorted list of model ids. Short timeout; never raises.

    Args:
        spec: ``{kind, base_url, api_key, headers, name}``. ``api_key`` is the raw
              secret typed by the user; if blank and ``name`` names a saved
              provider, its stored key is used (edit-without-retyping).

    Returns:
        ``{"ok": bool, "detail": str, "models": list[str]}``.
    """
    kind = str(spec.get("kind") or "anthropic").strip().lower()
    base_url = str(spec.get("base_url") or "").strip()
    raw_key = str(spec.get("api_key") or "").strip()
    name = str(spec.get("name") or "").strip()
    target = ProbeTarget(name=name, kind=kind, base_url=base_url)
    extra_headers = fill_hidden_headers(
        {str(k): str(v) for k, v in (spec.get("headers") or {}).items()},
        saved_provider_if_base_url_matches(load_effective_config(), target, _preset_base),
    )

    # BB-343: reuse a saved provider's key only when probing its configured base_url.
    api_key = raw_key or resolve_saved_key_for_probe(
        target,
        load_config=load_effective_config,
        preset_base=_preset_base,
        resolve_key=_resolve_key,
    )

    def _result(status: int, models: list[str]) -> dict[str, Any]:
        ok = status == 200
        if ok:
            detail = f"Connected · {len(models)} model{'' if len(models) == 1 else 's'} available"
        else:
            detail = f"HTTP {status}"
        return {"ok": ok, "detail": detail, "models": models}

    try:
        if kind == "ollama":
            root = base_url.rstrip("/") or "http://localhost:11434"
            if root.endswith("/v1"):
                root = root[:-3].rstrip("/")
            url = root + "/api/tags"
            validation = validate_gateway_outbound_url(url, allow_loopback=True)
            if not validation.ok:
                return {
                    "ok": False,
                    "detail": "blocked: base_url resolves to a private or loopback address",
                    "models": [],
                }
            status, body = _get_capped(url, 6.0, net_result=validation)
            return _result(status, _parse_models(kind, body))

        if kind == "anthropic":
            key = api_key or read_vendor_key(base_url)
            if not key:
                return {"ok": False, "detail": "no API key configured", "models": []}
            url, checked = locate_models(base_url)
            anthropic_headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            status, body = _get_capped(url, 8.0, anthropic_headers, net_result=checked)
            return _result(status, _parse_models(kind, body))

        # OpenAI-compatible family (openai-compatible, openrouter, groq, together,
        # deepseek, gemini): GET {base}/models with a Bearer token.
        if not api_key:
            return {"ok": False, "detail": "no API key configured", "models": []}
        endpoint = (base_url.rstrip("/") or _preset_base(kind)) + "/models"
        validation = validate_gateway_outbound_url(endpoint, allow_loopback=False)
        if not validation.ok:
            return {
                "ok": False,
                "detail": "blocked: base_url resolves to a private or loopback address",
                "models": [],
            }
        headers: dict[str, str] = {"Authorization": f"Bearer {api_key}"}
        headers.update(extra_headers)
        status, body = _get_capped(endpoint, 8.0, headers, net_result=validation)
        return _result(status, _parse_models(kind, body))

    except Exception as exc:
        return {"ok": False, "detail": str(exc)[:200], "models": []}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_key(ps: ProviderSettings) -> str | None:
    """Resolve the API key for a ProviderSettings from vault or env, or None."""
    # api_key_ref may point to the vault OR be an env-var name
    ref = ps.api_key_ref or ps.api_key_env or ""
    if ref:
        val = read_env(ref)
        if val:
            return val
        # Try vault
        try:
            vault = CredentialVault(secret_store=create_default_secret_store())
            token = vault.get_token(ref)
            return str(token) if token is not None else None
        except Exception:
            return None
    return None


def _preset_base(kind: str) -> str:
    """Default API base URL for an OpenAI-compatible provider kind."""
    from hachi.core.llm import _OPENAI_COMPAT_PRESETS

    if kind in _OPENAI_COMPAT_PRESETS:
        return str(_OPENAI_COMPAT_PRESETS[kind])
    return "https://api.openai.com/v1"


def _get_capped(
    url: str,
    timeout: float,
    headers: dict[str, str] | None = None,
    limit: int = 4_000_000,
    *,
    net_result: ValidationResult | None = None,
) -> tuple[int, bytes]:
    """GET *url* pinned to validated IPs and return status + at most *limit* bytes."""
    opts = PinnedGetConfig(timeout=timeout, headers=headers, limit=limit, net_result=net_result)
    return pinned_get_capped(url, opts, client_cls=httpx.Client)


def _parse_models(kind: str, body: bytes) -> list[str]:
    """Extract a sorted, de-duplicated list of model ids from a /models body.

    Handles the OpenAI shape ``{"data": [{"id": ...}]}``, the Anthropic shape
    (same ``data``/``id`` layout), and the Ollama ``{"models": [{"name": ...}]}``
    shape. Returns an empty list on any parse failure.
    """
    try:
        data = json.loads(body)
    except Exception:
        return []

    ids: list[str] = []
    if kind == "ollama":
        for m in (data.get("models") or []) if isinstance(data, dict) else []:
            mid = m.get("name") or m.get("model") if isinstance(m, dict) else None
            if mid:
                ids.append(str(mid))
    else:
        items = data.get("data") if isinstance(data, dict) else data
        if isinstance(items, list):
            for m in items:
                if isinstance(m, dict):
                    mid = m.get("id") or m.get("name")
                    if mid:
                        ids.append(str(mid))

    seen: set[str] = set()
    out: list[str] = []
    for mid in sorted(ids):
        if mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out[:500]
