"""Pure validation checks over a resolved Hachi configuration.

Separated from the CLI so the rules are unit-testable without I/O. The CLI
(`hachi config-validate`) supplies the loaded config plus the provider
API-key check result (which is network/env-bound) and renders the report.
"""

from __future__ import annotations

from typing import Any, get_args

from hachi.core.config._settings import MemoryBackend, PermissionTier, ProviderKind

# Derived from the settings Literals so this stays in sync with the schema.
_VALID_KINDS = set(get_args(ProviderKind))
_VALID_TIERS = set(get_args(PermissionTier))
_VALID_MEMORY_BACKENDS = set(get_args(MemoryBackend))
_VALID_SCAN_HOOKS = frozenset({"noop", "clamav", "reject"})
_VALID_OBS_EXPORTERS = frozenset({"console", "otlp", "langfuse"})


def _check(name: str, ok: bool, detail: str = "") -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _validate_optional_sections(config: object) -> list[dict[str, Any]]:
    """Validate optional files, memory, observability, and routing.resilience sections."""
    checks: list[dict[str, Any]] = []

    files = getattr(config, "files", None)
    if files is not None:
        hook = str(getattr(files, "scan_hook", "noop")).strip().lower()
        checks.append(
            _check(
                "files_scan_hook",
                hook in _VALID_SCAN_HOOKS,
                f"scan_hook='{hook}'"
                if hook in _VALID_SCAN_HOOKS
                else f"unknown files.scan_hook: {hook!r}",
            )
        )
        max_bytes = getattr(files, "max_size_bytes", 0)
        ok_bytes = isinstance(max_bytes, int) and not isinstance(max_bytes, bool) and max_bytes > 0
        checks.append(_check("files_max_size_bytes", ok_bytes, f"max_size_bytes={max_bytes}"))

    memory = getattr(config, "memory", None)
    if memory is not None:
        backend = getattr(memory, "backend", "")
        checks.append(
            _check(
                "memory_backend",
                backend in _VALID_MEMORY_BACKENDS,
                f"backend='{backend}'"
                if backend in _VALID_MEMORY_BACKENDS
                else f"unknown memory.backend: {backend!r}",
            )
        )

    obs = getattr(config, "observability", None)
    if obs is not None:
        exporter = str(getattr(obs, "exporter", "")).strip().lower()
        checks.append(
            _check(
                "observability_exporter",
                exporter in _VALID_OBS_EXPORTERS,
                f"exporter='{exporter}'"
                if exporter in _VALID_OBS_EXPORTERS
                else f"unknown observability.exporter: {exporter!r}",
            )
        )

    routing = getattr(config, "routing", None)
    resilience = getattr(routing, "resilience", None) if routing is not None else None
    if resilience is not None:
        attempts = getattr(resilience, "max_attempts", 1)
        timeout_s = getattr(resilience, "timeout_s", 1.0)
        ok_res = (
            isinstance(attempts, int)
            and not isinstance(attempts, bool)
            and attempts >= 1
            and isinstance(timeout_s, int | float)
            and not isinstance(timeout_s, bool)
            and timeout_s > 0
        )
        checks.append(
            _check(
                "routing_resilience",
                ok_res,
                f"max_attempts={attempts}, timeout_s={timeout_s}",
            )
        )

    return checks


def validate_config(
    config: Any,
    *,
    provider_key_ok: bool | None = None,
    provider_key_detail: str = "",
) -> dict[str, Any]:
    """Run the schema/consistency checks over a resolved ``config``.

    Args:
        config: A resolved config object (``ResolvedConfig``) with ``provider``,
            ``permissions``, and ``agent`` sections.
        provider_key_ok: Result of the provider API-key check (network/env-bound,
            done by the caller). ``None`` skips that check.
        provider_key_detail: Human-readable detail for the key check.

    Returns:
        ``{"ok": bool, "checks": [{"name", "ok", "detail"}, ...]}``.
    """
    provider = getattr(config, "provider", None)
    permissions = getattr(config, "permissions", None)
    agent = getattr(config, "agent", None)

    checks: list[dict[str, Any]] = []

    kind = getattr(provider, "kind", "")
    checks.append(
        _check(
            "provider_kind",
            kind in _VALID_KINDS,
            f"kind='{kind}'" if kind in _VALID_KINDS else f"unknown provider kind: {kind!r}",
        )
    )

    tier = getattr(permissions, "tier", "")
    checks.append(
        _check(
            "permission_tier",
            tier in _VALID_TIERS,
            f"tier='{tier}'" if tier in _VALID_TIERS else f"unknown permission tier: {tier!r}",
        )
    )

    max_tokens = getattr(agent, "max_tokens", 0)
    checks.append(
        _check(
            "max_tokens",
            isinstance(max_tokens, int) and max_tokens > 0,
            f"max_tokens={max_tokens}",
        )
    )

    # The model guardrail: if an allowlist is configured, the active model must be
    # in it. Otherwise the configured model can never actually be selected.
    model = getattr(provider, "model", "")
    allowed = list(getattr(provider, "allowed_models", []) or [])
    if allowed:
        in_list = model in allowed
        checks.append(
            _check(
                "model_allowlist",
                in_list,
                f"model '{model}' is in allowed_models"
                if in_list
                else f"configured model '{model}' is NOT in allowed_models {allowed} "
                "(it would be blocked)",
            )
        )

    checks.extend(_validate_optional_sections(config))

    if provider_key_ok is not None:
        checks.append(_check("provider_api_key", provider_key_ok, provider_key_detail))

    return {"ok": all(c["ok"] for c in checks), "checks": checks}
