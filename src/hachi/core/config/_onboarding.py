from __future__ import annotations

import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field

from hachi.core import security
from hachi.core.config._cost_caps import parse_cost_cap
from hachi.core.config._first_start import has_chosen_provider
from hachi.core.config._loader import (
    load_effective_config,
    read_env,
    set_env,
    unset_env,
)
from hachi.core.config._model_change import follow_provider
from hachi.core.config._paths import (
    HachiPaths,
    ensure_directories,
    get_hachi_paths,
)
from hachi.core.config._permission_tier import read_folder_answer, save_permission_tier
from hachi.core.config._provider_answers import apply_connection_answers
from hachi.core.config._provider_keys import locate_server, sendable_key_variable
from hachi.core.config._saved_settings import edit_saved_settings, use_provider_in_force
from hachi.core.config._settings import DEFAULT_MODEL, PermissionTier, ProviderKind
from hachi.core.storage import atomic_write_json, quarantine_corrupt_file
from hachi.gateway.workspace import install_optional_skill_pack

logger = logging.getLogger(__name__)

SetupTier = Literal["lightning", "recommended", "enhanced", "power"]
SetupStep = Literal["welcome", "provider", "safety", "memory", "integrations", "advanced", "finish"]


class OnboardingState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    setup_version: int = 1
    selected_tier: str | None = None
    completed_steps: list[str] = Field(default_factory=list)
    last_seen_release: str | None = None
    migration_markers: dict[str, str] = Field(default_factory=dict)


class SetupPlan(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tier: SetupTier
    steps: list[SetupStep] = Field(default_factory=list)
    answers: dict[str, Any] = Field(default_factory=dict)
    enable_memory: bool = True
    show_integrations: bool = False
    show_advanced: bool = False


TIER_STEP_PLANS: dict[str, list[SetupStep]] = {
    "lightning": ["welcome", "provider", "safety", "finish"],
    "recommended": ["welcome", "provider", "safety", "memory", "finish"],
    "enhanced": ["welcome", "provider", "safety", "memory", "integrations", "finish"],
    "power": ["welcome", "provider", "safety", "memory", "integrations", "advanced", "finish"],
}


_PROVIDER_KINDS = {
    "anthropic",
    "openai-compatible",
    "openrouter",
    "groq",
    "together",
    "deepseek",
    "ollama",
    "gemini",
    "chatgpt-web",
}
_PERMISSION_TIERS = {"sandbox", "guided", "unrestricted"}

# Providers that require an API key (ollama runs locally and does not).
_KEYLESS_PROVIDERS = {"ollama"}


def provider_requires_api_key(
    kind: str, *, base_url: str | None = None, api_key_env: str | None = None
) -> bool:
    """Whether this provider configuration must resolve an API key to be usable.

    A self-hosted OpenAI-compatible endpoint is normally unauthenticated: the user
    points Hachi at a server on their own machine and configures no key reference.
    Demanding a key for that shape would bounce them back into setup on every boot
    even though the endpoint answers fine. The vendor's own server always needs one.
    """
    kind_n = (kind or "").strip().lower()
    if kind_n in _KEYLESS_PROVIDERS:
        return False
    if (base_url or "").strip() and not (api_key_env or "").strip():
        return is_own_server(kind_n, base_url)
    return True


# Sensible default model + the env var users are most likely to have set, per provider.
# Used by the conversational quickstart so non-technical users don't have to know
# model identifiers.
_PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "anthropic": {"model": DEFAULT_MODEL, "api_key_env": "ANTHROPIC_API_KEY"},
    "openai-compatible": {"model": "gpt-6-luna", "api_key_env": "OPENAI_API_KEY"},
    "openrouter": {"model": "openai/gpt-6-luna", "api_key_env": "OPENROUTER_API_KEY"},
    "groq": {"model": "openai/gpt-oss-120b", "api_key_env": "GROQ_API_KEY"},
    "together": {
        "model": "meta-models/Muse-Glimmer-30B",
        "api_key_env": "TOGETHER_API_KEY",
    },
    "deepseek": {"model": "deepseek-flash", "api_key_env": "DEEPSEEK_API_KEY"},
    "ollama": {"model": "llama3.1", "api_key_env": ""},
    "gemini": {"model": "gemini-3.5-flash-lite", "api_key_env": "GEMINI_API_KEY"},
    "chatgpt-web": {"model": "gpt-4o", "api_key_env": "CHATGPT_SESSION_TOKEN"},
}


def default_model_for(kind: str) -> str:
    """Return a reasonable default model id for a provider kind."""
    return _PROVIDER_DEFAULTS.get(kind.strip().lower(), {}).get("model", "")


def default_api_key_env_for(kind: str) -> str:
    """Return the conventional API-key env var name for a provider kind."""
    return _PROVIDER_DEFAULTS.get(kind.strip().lower(), {}).get("api_key_env", "")


def looks_like_env_var_name(value: str) -> bool:
    """True when ``value`` is shaped like an env-var NAME (UPPER_SNAKE), not a raw secret.

    Used to tell apart an ``api_key_ref`` that legitimately *references* a secret
    (e.g. ``"ANTHROPIC_API_KEY"``) from a raw key a client mistakenly placed in
    that field (e.g. ``"sk-ant-..."``, which has lowercase + hyphens).
    """
    return bool(re.fullmatch(r"[A-Z][A-Z0-9_]*", (value or "").strip()))


@dataclass(frozen=True)
class KeyPersistResult:
    """Outcome of persisting a provider API key."""

    env_name: str | None
    storage: Literal["keyring", "dotenv", "env_only", "none"]
    location: str = ""


@dataclass(frozen=True)
class ProviderProbeResult:
    """Outcome of a live connectivity check against a configured LLM provider."""

    ok: bool
    message: str
    status_code: int | None = None
    latency_ms: int | None = None
    models: list[str] = field(default_factory=list)

    def lists_model(self, model: str) -> bool:
        """Return whether the provider has *model*, or names no models at all.

        A list can hold only the dated name of a model, such as ``claude-haiku-4-5-20251001``.
        """
        return not self.models or any(
            name == model or name.startswith(f"{model}-20") for name in self.models
        )


# Key portal URLs displayed inline during guided setup when a user needs a key.
PROVIDER_KEY_URLS: dict[str, str] = {
    "anthropic": "https://console.anthropic.com/settings/keys",
    "openai-compatible": "https://platform.openai.com/api-keys",
    "gemini": "https://aistudio.google.com/apikey",
    "openrouter": "https://openrouter.ai/keys",
    "groq": "https://console.groq.com/keys",
    "deepseek": "https://platform.deepseek.com/api_keys",
    "together": "https://api.together.xyz/settings/api-keys",
}

_PROVIDER_PROBE_BASE_URLS: dict[str, str] = {
    "anthropic": "https://api.anthropic.com",
    "openai-compatible": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "together": "https://api.together.xyz/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "ollama": "http://127.0.0.1:11434/v1",
}


def is_own_server(kind: str, base_url: str | None) -> bool:
    """Return whether *base_url* is the address of the provider that *kind* names."""
    own = _PROVIDER_PROBE_BASE_URLS.get(kind, "https://api.openai.com/v1")
    return locate_server(kind, base_url, own)[1]


def key_variable_for(kind: str, base_url: str | None) -> str:
    """Return the variable that a key is saved under when the user types it for a provider.

    Each address besides the vendor's has a name of its own, so that no key replaces another
    one or goes to the wrong server. The server's name in it can be the same for two addresses,
    so a checksum of the address follows. It is empty for a provider without a key.
    """
    vendor = default_api_key_env_for(kind)
    if not vendor or not base_url or is_own_server(kind, base_url):
        return vendor
    address = urlparse(base_url.strip().rstrip("/"))
    host = address.netloc.rpartition("@")[2].lower()
    checksum = sha256(address._replace(netloc=host).geturl().encode()).hexdigest()[:8]
    server = re.sub(r"[^a-z0-9]+", "_", host).strip("_")
    return "_".join(filter(None, ("HACHI_SERVER", server, checksum, "API_KEY"))).upper()


def _persist_to_dotenv(paths: HachiPaths, env_name: str, key: str) -> KeyPersistResult:
    """Write the key to the ``0600`` ``config_dir/.env`` file, or keep it in this session."""
    env_file = paths.config_dir / ".env"
    try:
        security.write_dotenv_value(env_file, env_name, key)
    except OSError:
        return KeyPersistResult(
            env_name=env_name,
            storage="env_only",
            location="current session only",
        )
    return KeyPersistResult(env_name=env_name, storage="dotenv", location=str(env_file))


def persist_provider_api_key_with_fallback(
    kind: str,
    raw_key: str,
    *,
    api_key_env: str | None = None,
    paths: HachiPaths | None = None,
    secret_store: Any | None = None,
) -> KeyPersistResult:
    """Persist a provider API key to the OS keyring, falling back to ``config_dir/.env``.

    Always exports the key into ``os.environ`` for the running process. The store
    write runs in a bounded worker and is verified by read-back, so a locked
    keychain cannot hold the terminal open and a silent keyring failure (common on
    headless Linux, WSL, and containers) falls back to a ``0600`` ``.env`` file
    under ``paths.config_dir`` rather than losing the key on exit.
    ``HACHI_SECRET_STORE=dotenv`` keeps every write on that file.
    """
    key = (raw_key or "").strip()
    if not key:
        return KeyPersistResult(env_name=None, storage="none")
    env_name = (api_key_env or default_api_key_env_for(kind) or "").strip()
    if not env_name:
        return KeyPersistResult(env_name=None, storage="none")

    resolved_paths = paths if paths is not None else get_hachi_paths()
    backend = security.read_secret_store_backend()
    set_env(env_name, key)
    if backend == "dotenv":
        return _persist_to_dotenv(resolved_paths, env_name, key)

    try:
        store = secret_store
        if store is None:
            store = security.create_default_secret_store(paths=resolved_paths)
        if security.set_secret_with_timeout(
            store, env_name, key, timeout_s=security.SECRET_STORE_TIMEOUT_S
        ):
            return KeyPersistResult(
                env_name=env_name,
                storage="keyring",
                location="OS secret store (keyring)",
            )
    except security.SecretStoreTimeoutError:
        logger.warning(
            "secret_store: %s did not answer in time; using %s",
            env_name,
            resolved_paths.config_dir / ".env",
        )
    except Exception as exc:
        logger.debug("secret_store: %s was not stored (%s)", env_name, type(exc).__name__)

    return _persist_to_dotenv(resolved_paths, env_name, key)


def forget_provider_api_key(
    kind: str,
    *,
    api_key_env: str | None = None,
    paths: HachiPaths | None = None,
    secret_store: Any | None = None,
) -> list[str]:
    """Remove a remembered provider API key from **every** store it may live in.

    A key rejected by a live probe must not survive anywhere, otherwise the next
    setup pass finds it again and silently re-uses it: ``validate_provider``
    checks the process env *and* the OS keyring, so clearing only ``os.environ``
    (the pre-BB-121 behavior) left the rejected key in place and the wizard
    skipped the "paste a key" prompt (issue #196).

    Clears, best effort, in this order:

    1. ``os.environ[env_name]`` for the running process;
    2. the ``0600`` ``config_dir/.env`` fallback written on headless machines;
    3. the OS keyring and the encrypted file, verified by read-back.

    Returns a short human-readable list of the places a key was actually
    removed from, so the caller can tell the user what changed. An empty list
    means nothing was stored under that name.
    """
    env_name = (api_key_env or default_api_key_env_for(kind) or "").strip()
    if not env_name:
        return []

    resolved_paths = paths if paths is not None else get_hachi_paths()
    cleared: list[str] = []

    if unset_env(env_name):
        cleared.append("this session's environment")

    # Before the stores, because they refuse a key that is still in this file.
    env_file = resolved_paths.config_dir / ".env"
    try:
        removed = security.remove_dotenv_value(env_file, env_name)
    except OSError:
        removed = False
    if removed:
        cleared.append(str(env_file))

    try:
        store = secret_store
        if store is None:
            from hachi.core.security import create_default_secret_store

            store = create_default_secret_store(paths=resolved_paths)
        # Only report the keyring when a key was actually there and is now gone;
        # "get() is None" alone is also true when nothing was ever stored.
        had_key = store.get(env_name) is not None
        try:
            store.delete(env_name)
        except security.KeyStoreError as exc:  # The stores that Hachi can open are clear.
            logger.warning("A copy of the rejected %s may be left: %s", env_name, exc.detail)
        if had_key and store.get(env_name) is None:
            cleared.append("the OS secret store")
    except Exception:
        # A keyring that cannot delete is reported as "not cleared"; the caller
        # still forces the prompt, so a new key overwrites it either way.
        pass

    return cleared


def persist_provider_api_key(
    kind: str,
    raw_key: str,
    *,
    api_key_env: str | None = None,
    secret_store: Any | None = None,
    paths: HachiPaths | None = None,
) -> str | None:
    """Persist a raw provider API key to the secret store + process env.

    Mirrors the TUI's paste-key flow: the key is written to the OS secret store
    (keyring) under the provider's conventional env-var name AND exported into
    ``os.environ`` for the running process, so the next LLM client build resolves
    it. The raw secret is never written to the config file; only the env-var
    *name* is (returned here, to be stored as ``api_key_ref`` / ``api_key_env``).

    Returns the env-var name, or ``None`` when there is nothing to persist
    (blank key, or a provider with no conventional env var).
    """
    return persist_provider_api_key_with_fallback(
        kind,
        raw_key,
        api_key_env=api_key_env,
        paths=paths,
        secret_store=secret_store,
    ).env_name


def _normalize_ollama_root(base_url: str | None) -> str:
    raw = (base_url or read_env("OLLAMA_HOST") or "http://127.0.0.1:11434").strip()
    raw = raw.rstrip("/")
    if raw.endswith("/v1"):
        raw = raw[:-3]
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    return raw


def probe_provider_connection(
    *,
    kind: str,
    api_key: str | None = None,
    api_key_env: str | None = None,
    base_url: str | None = None,
    timeout_s: float = 8.0,
    transport: httpx.BaseTransport | None = None,
) -> ProviderProbeResult:
    """Verify live reachability & credentials for a provider before finishing setup.

    Performs a lightweight read-only metadata request (``/v1/models`` or Ollama
    ``/api/tags``) so invalid API keys, missing credits, or a stopped Ollama
    daemon are caught immediately with plain-English remediation instead of
    crashing on the user's first message.
    """
    kind_n = (kind or "").strip().lower()
    if kind_n not in _PROVIDER_KINDS:
        return ProviderProbeResult(
            ok=False,
            message=f"Unknown provider '{kind}'.",
        )

    # The endpoint is called with the user's credentials attached, so only
    # http(s) may be reached, never file:// or another local scheme.
    explicit_endpoint = bool((base_url or "").strip())
    if explicit_endpoint:
        scheme = urlparse(str(base_url)).scheme.lower()
        if scheme not in ("http", "https"):
            return ProviderProbeResult(
                ok=False,
                message=(
                    f"Unsupported base URL scheme '{scheme}' for {kind_n}. Use http:// "
                    "for a local service or https:// for a remote one."
                ),
            )

    client_kwargs: dict[str, Any] = {"timeout": timeout_s, "follow_redirects": False}
    if transport is not None:
        client_kwargs["transport"] = transport

    if kind_n == "ollama":
        root = _normalize_ollama_root(base_url)
        url = f"{root}/api/tags"
        start = time.monotonic()
        try:
            with httpx.Client(**client_kwargs) as client:
                resp = client.get(url)
            latency_ms = int((time.monotonic() - start) * 1000)
        except httpx.ConnectError:
            return ProviderProbeResult(
                ok=False,
                message=(
                    f"Could not reach Ollama at {root}. Start it with `ollama serve` "
                    "(or open the Ollama app) and retry."
                ),
            )
        except httpx.TimeoutException:
            return ProviderProbeResult(
                ok=False,
                message=f"Timed out connecting to Ollama at {root}. Check that it is running.",
            )
        except httpx.HTTPError as exc:
            return ProviderProbeResult(
                ok=False,
                message=f"Ollama connection error: {exc}",
            )

        if resp.status_code != 200:
            return ProviderProbeResult(
                ok=False,
                status_code=resp.status_code,
                latency_ms=latency_ms,
                message=f"Ollama returned HTTP {resp.status_code} at {url}.",
            )

        models: list[str] = []
        try:
            payload = resp.json()
            for item in payload.get("models", []) or []:
                name = str(item.get("name", "")).strip()
                if name:
                    models.append(name)
        except Exception:
            models = []

        if not models:
            return ProviderProbeResult(
                ok=False,
                status_code=200,
                latency_ms=latency_ms,
                models=[],
                message=(
                    "Ollama is running, but no models are installed yet. "
                    "Pull one first (e.g. `ollama pull llama3.1`) and retry."
                ),
            )

        return ProviderProbeResult(
            ok=True,
            status_code=200,
            latency_ms=latency_ms,
            models=models,
            message=f"Ollama connected ({len(models)} model(s) ready, {latency_ms}ms).",
        )

    # Cloud / OpenAI-compatible / Anthropic providers require a key.
    own = _PROVIDER_PROBE_BASE_URLS.get(kind_n, "https://api.openai.com/v1")
    address, is_own = locate_server(kind_n, base_url, own)
    env_name = sendable_key_variable(
        default_api_key_env_for(kind_n), api_key_env, is_own_address=is_own
    ).strip()
    env_val = read_env(env_name, "").strip() if env_name else ""
    resolved_key = (api_key or "").strip() or env_val
    if not resolved_key and env_name and is_own:
        try:
            from hachi.core.security import create_default_secret_store

            stored = create_default_secret_store().get(env_name)
            if stored:
                resolved_key = stored.strip()
        except Exception:
            pass

    if not resolved_key and is_own and not explicit_endpoint:
        portal = PROVIDER_KEY_URLS.get(kind_n, "")
        hint = f" Get one at {portal}" if portal else ""
        return ProviderProbeResult(
            ok=False,
            message=f"No API key provided for {kind_n} ({env_name}).{hint}",
        )

    if kind_n == "anthropic":
        url = f"{address}/v1/models"
        headers: dict[str, str] = {"anthropic-version": "2023-06-01"}
        if resolved_key:
            headers["x-api-key"] = resolved_key
    else:
        url = f"{address}/models"
        # A user-supplied endpoint may be an unauthenticated local server: send no
        # Authorization header rather than an empty bearer token.
        headers = {"Authorization": f"Bearer {resolved_key}"} if resolved_key else {}

    start = time.monotonic()
    try:
        with httpx.Client(**client_kwargs) as client:
            resp = client.get(url, headers=headers)
        latency_ms = int((time.monotonic() - start) * 1000)
    except httpx.TimeoutException:
        return ProviderProbeResult(
            ok=False,
            message=f"Connection to {kind_n} timed out. Check your internet connection or proxy.",
        )
    except httpx.ConnectError:
        return ProviderProbeResult(
            ok=False,
            message=f"Could not reach {url}. Check your network connection or custom base URL.",
        )
    except httpx.HTTPError as exc:
        return ProviderProbeResult(
            ok=False,
            message=f"Network error contacting {kind_n}: {exc}",
        )

    if resp.status_code == 200:
        discovered: list[str] = []
        try:
            data = resp.json().get("data", []) or []
            for entry in data:
                mid = str(entry.get("id", "")).strip()
                if mid.startswith("models/"):
                    mid = mid[len("models/") :]
                if mid:
                    discovered.append(mid)
        except Exception:
            discovered = []
        return ProviderProbeResult(
            ok=True,
            status_code=200,
            latency_ms=latency_ms,
            models=discovered,
            message=f"Connected to {kind_n} ({latency_ms}ms).",
        )

    if resp.status_code in (401, 403):
        return ProviderProbeResult(
            ok=False,
            status_code=resp.status_code,
            latency_ms=latency_ms,
            message=(
                f"API key rejected by {kind_n} (HTTP {resp.status_code}). "
                "Double-check that you copied the full key without extra spaces."
            ),
        )

    if resp.status_code in (402, 429):
        return ProviderProbeResult(
            ok=False,
            status_code=resp.status_code,
            latency_ms=latency_ms,
            message=(
                f"{kind_n} returned HTTP {resp.status_code} "
                "(rate limited or insufficient credits). "
                "Check billing/quota on your provider dashboard."
            ),
        )

    return ProviderProbeResult(
        ok=False,
        status_code=resp.status_code,
        latency_ms=latency_ms,
        message=f"{kind_n} returned unexpected HTTP {resp.status_code} from {url}.",
    )


def resolve_provider_model(
    kind: str,
    model: str | None,
    *,
    previous_kind: str | None = None,
    previous_model: str | None = None,
) -> str:
    """Return a provider-appropriate model, preserving explicit overrides."""
    normalized_kind = kind.strip().lower()
    default_model = default_model_for(normalized_kind)
    resolved_model = (model or "").strip()
    previous_kind_n = previous_kind.strip().lower() if previous_kind else ""
    previous_model_n = previous_model.strip() if previous_model else ""

    if previous_kind_n and previous_model_n and normalized_kind != previous_kind_n:
        if not resolved_model or resolved_model == previous_model_n:
            return default_model or resolved_model or previous_model_n

    if resolved_model:
        return resolved_model
    return default_model or previous_model_n


class OnboardingService:
    def __init__(self, paths: HachiPaths | None = None):
        self.paths: HachiPaths = paths if paths is not None else get_hachi_paths()
        ensure_directories(self.paths)

    def resume_state(self) -> OnboardingState:
        path = self.paths.onboarding_state_file
        if not path.exists():
            return OnboardingState()

        try:
            return OnboardingState.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            # BB-51: quarantine the unparseable file BEFORE returning the empty
            # default, so the next save_state() can't silently clobber it.
            quarantine_corrupt_file(path)
            return OnboardingState()

    def save_state(self, state: OnboardingState) -> Path:
        dest: Path = self.paths.onboarding_state_file
        atomic_write_json(dest, state.model_dump(mode="json"))
        return dest

    def detect_environment(self, project_dir: Path | None = None) -> dict[str, Any]:
        """Probe the runtime environment for available providers and credentials.

        Returns a flat dict of boolean flags suitable for auto-selection logic.
        Keys ending in ``_env`` mean the corresponding API-key env var is set.
        Ollama is detected by CLI presence (no key needed).
        """
        return {
            "anthropic_env": bool(read_env("ANTHROPIC_API_KEY")),
            "openai_env": bool(read_env("OPENAI_API_KEY")),
            "groq_env": bool(read_env("GROQ_API_KEY")),
            "together_env": bool(read_env("TOGETHER_API_KEY")),
            "deepseek_env": bool(read_env("DEEPSEEK_API_KEY")),
            "openrouter_env": bool(read_env("OPENROUTER_API_KEY")),
            "gemini_env": bool(read_env("GEMINI_API_KEY") or read_env("GOOGLE_AI_API_KEY")),
            "ollama_cli": shutil.which("ollama") is not None,
            "project_dir": str(project_dir) if project_dir else None,
        }

    def best_provider_from_env(self) -> dict[str, str] | None:
        """Return the highest-priority auto-detected provider config, or None.

        Priority (highest first):
        anthropic → openai-compatible → groq → together → deepseek → openrouter → gemini → ollama.
        Returns a provider dict ready for ``apply_setup`` / ``build_tier_plan``.
        """
        detected = self.detect_environment()
        if detected["anthropic_env"]:
            return {
                "kind": "anthropic",
                "model": _PROVIDER_DEFAULTS["anthropic"]["model"],
                "api_key_env": "ANTHROPIC_API_KEY",
            }
        if detected["openai_env"]:
            return {
                "kind": "openai-compatible",
                "model": _PROVIDER_DEFAULTS["openai-compatible"]["model"],
                "api_key_env": "OPENAI_API_KEY",
            }
        if detected["groq_env"]:
            return {
                "kind": "groq",
                "model": _PROVIDER_DEFAULTS["groq"]["model"],
                "api_key_env": "GROQ_API_KEY",
            }
        if detected["together_env"]:
            return {
                "kind": "together",
                "model": _PROVIDER_DEFAULTS["together"]["model"],
                "api_key_env": "TOGETHER_API_KEY",
            }
        if detected["deepseek_env"]:
            return {
                "kind": "deepseek",
                "model": _PROVIDER_DEFAULTS["deepseek"]["model"],
                "api_key_env": "DEEPSEEK_API_KEY",
            }
        if detected["openrouter_env"]:
            return {
                "kind": "openrouter",
                "model": _PROVIDER_DEFAULTS["openrouter"]["model"],
                "api_key_env": "OPENROUTER_API_KEY",
            }
        if detected["gemini_env"]:
            api_key_env = "GEMINI_API_KEY" if read_env("GEMINI_API_KEY") else "GOOGLE_AI_API_KEY"
            return {
                "kind": "gemini",
                "model": _PROVIDER_DEFAULTS["gemini"]["model"],
                "api_key_env": api_key_env,
            }
        if detected["ollama_cli"]:
            return {
                "kind": "ollama",
                "base_url": "http://127.0.0.1:11434/v1",
                "model": _PROVIDER_DEFAULTS["ollama"]["model"],
            }
        return None

    def validate_provider(
        self,
        *,
        kind: str,
        api_key_env: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> tuple[bool, str]:
        """Check that a provider is usable BEFORE the first chat.

        Without this check, a missing/typo'd API key only surfaces when the agent
        first tries to answer, the most common stumbling block for non-technical
        users. This
        validates the provider kind and that an API key is actually resolvable
        (passed directly, or present in the named/conventional environment
        variable). Local providers (ollama) and keyless custom endpoints need no key.

        Returns ``(ok, message)`` where ``message`` is human-friendly guidance.
        """
        kind_n = (kind or "").strip().lower()
        if kind_n not in _PROVIDER_KINDS:
            return False, (
                f"Unknown provider '{kind}'. Choose one of: {', '.join(sorted(_PROVIDER_KINDS))}."
            )
        if not provider_requires_api_key(kind_n, base_url=base_url, api_key_env=api_key_env):
            return True, "Local or keyless endpoint. No API key required."

        env_name = (api_key_env or default_api_key_env_for(kind_n)).strip()
        resolved = api_key or (read_env(env_name) if env_name else None)
        # Also check the secret store (keyring): a key pasted during a prior
        # setup run is stored there and does not reappear in os.environ after a
        # restart, but the LLM client can still use it.
        if not resolved and env_name:
            try:
                from hachi.core.security import create_default_secret_store

                resolved = create_default_secret_store().get(env_name)
            except Exception:
                pass
        if not resolved:
            return False, (
                f"No API key found for {kind_n}. Set it first, e.g.:\n"
                f"  export {env_name or 'YOUR_API_KEY_ENV'}=sk-...\n"
                "then re-run setup."
            )
        source = "keyring" if not read_env(env_name) else env_name
        return True, f"API key found ({source})."

    def quick_setup(
        self,
        *,
        kind: str,
        model: str | None = None,
        api_key_env: str | None = None,
        permission_tier: str = "guided",
        enable_memory: bool = True,
    ) -> SetupPlan:
        """One-call conversational setup: pick provider + safety, persist, done.

        Wraps :meth:`build_tier_plan` + :meth:`apply_setup` with non-technical
        defaults (sensible model per provider, guided safety tier, memory on) so a
        brand-new user is ready after answering a couple of plain questions.
        """
        kind_n = (kind or "").strip().lower()
        if kind_n not in _PROVIDER_KINDS:
            raise ValueError(f"kind must be one of: {', '.join(sorted(_PROVIDER_KINDS))}")
        resolved_model = (model or default_model_for(kind_n)).strip()
        resolved_env = (api_key_env or default_api_key_env_for(kind_n)).strip() or None

        answers = {
            "provider": {
                "kind": kind_n,
                "model": resolved_model,
                "api_key_env": resolved_env,
            },
            "permission_tier": permission_tier,
        }
        tier = "recommended" if enable_memory else "lightning"
        plan_payload = self.build_tier_plan(tier, answers)
        return self.apply_setup(plan_payload)

    def needs_setup(self, project_dir: Path | None = None) -> bool:
        """Whether setup still has to pick a provider, which is never so once a user chose one."""
        state = self.resume_state()
        if has_chosen_provider(
            self.paths, project_dir, setup_tier=state.selected_tier, steps=state.completed_steps
        ):
            return False
        is_marked_done = {"provider", "safety"}.issubset(state.completed_steps)
        return not is_marked_done or self.needs_provider_key(project_dir)

    def needs_provider_key(self, project_dir: Path | None = None) -> bool:
        """Whether the configured provider needs an API key that can't be found."""
        config = load_effective_config(project_dir=project_dir, paths=self.paths)
        kind = str(config.provider.kind).strip().lower()
        if provider_requires_api_key(
            kind,
            base_url=config.provider.base_url,
            api_key_env=config.provider.api_key_env,
        ):
            env_name = (config.provider.api_key_env or default_api_key_env_for(kind) or "").strip()
            api_key_ref = (config.provider.api_key_ref or "").strip()

            resolved: str | None = read_env(env_name) if env_name else None
            if not resolved:
                lookup = api_key_ref or env_name
                if lookup:
                    try:
                        from hachi.core.security import create_default_secret_store

                        resolved = create_default_secret_store().get(lookup)
                    except Exception:
                        pass
            if not resolved:
                return True

        return False

    def build_tier_plan(self, tier: str, answers: dict[str, Any]) -> dict[str, Any]:
        normalized_tier = str(tier).strip().lower()
        if normalized_tier not in TIER_STEP_PLANS:
            normalized_tier = "lightning"

        # Memory is core to the product, so enable it on ALL tiers, including
        # lightning.  The lightning tier stays fast and minimal (no memory
        # *setup step* in its flow) but the resulting config activates memory so
        # users who choose the fastest path still benefit from retention.
        return SetupPlan(
            tier=normalized_tier,  # type: ignore[arg-type]
            steps=TIER_STEP_PLANS[normalized_tier],
            answers=dict(answers),
            enable_memory=True,
            show_integrations=normalized_tier in {"enhanced", "power"},
            show_advanced=normalized_tier == "power",
        ).model_dump(mode="python")

    def apply_setup(self, plan_payload: dict[str, Any]) -> SetupPlan:
        plan = SetupPlan.model_validate(plan_payload)
        custom_paths = read_folder_answer(plan.answers.get("allowed_paths"))
        with edit_saved_settings(self.paths) as config:
            # A plan without a provider keeps the saved one.
            provider = plan.answers.get("provider")
            if provider and isinstance(provider, dict):
                use_provider_in_force(config)
                current_provider_kind = str(config.provider.kind).strip()
                current_provider_model = str(config.provider.model).strip()
                kind = provider.get("kind")
                model = provider.get("model")
                api_key_ref = provider.get("api_key_ref")

                if kind is not None:
                    normalized_kind = str(kind).strip()
                    if normalized_kind not in _PROVIDER_KINDS:
                        raise ValueError(
                            "provider.kind must be one of: anthropic, openai-compatible, ollama"
                        )
                    config.provider.kind = cast(ProviderKind, normalized_kind)
                else:
                    normalized_kind = current_provider_kind

                if model is not None:
                    normalized_model = str(model).strip()
                    if not normalized_model:
                        raise ValueError("provider.model cannot be empty")
                    config.provider.model = resolve_provider_model(
                        normalized_kind,
                        normalized_model,
                        previous_kind=current_provider_kind,
                        previous_model=current_provider_model,
                    )
                elif normalized_kind != current_provider_kind:
                    config.provider.model = resolve_provider_model(
                        normalized_kind,
                        None,
                        previous_kind=current_provider_kind,
                        previous_model=current_provider_model,
                    )
                follow_provider(config, current_provider_kind, current_provider_model)

                # API key handling. The web wizard sends the raw key as `api_key`;
                # older clients sent it as `api_key_ref`. A raw secret must never land
                # in the config file: persist it to the secret store + process env
                # and record only the env-var NAME.
                raw_key = provider.get("api_key")
                if not raw_key and api_key_ref and not looks_like_env_var_name(str(api_key_ref)):
                    raw_key = api_key_ref
                    provider = {**provider, "api_key_ref": None}

                apply_connection_answers(
                    config.provider, provider, kind_changed=normalized_kind != current_provider_kind
                )

                if raw_key:
                    env_name = persist_provider_api_key(
                        normalized_kind,
                        str(raw_key),
                        api_key_env=config.provider.api_key_env
                        or key_variable_for(normalized_kind, config.provider.base_url),
                        paths=self.paths,
                    )
                    if env_name:
                        config.provider.api_key_ref = env_name
                        config.provider.api_key_env = env_name

            safety_tier = plan.answers.get("permission_tier")
            if safety_tier is not None:
                normalized_tier = str(safety_tier).strip()
                if normalized_tier not in _PERMISSION_TIERS:
                    raise ValueError(
                        "permission_tier must be one of: sandbox, guided, unrestricted"
                    )
                config.permissions.tier = cast(PermissionTier, normalized_tier)

            limits_answers = plan.answers.get("limits")
            if isinstance(limits_answers, dict):
                for limit_field in (
                    "max_daily_cost_usd",
                    "max_session_cost_usd",
                    "max_turn_cost_usd",
                ):
                    if limit_field in limits_answers:
                        raw_val = limits_answers[limit_field]
                        if raw_val is None:
                            setattr(config.limits, limit_field, None)
                        elif isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                            cap = parse_cost_cap(raw_val, f"limits.{limit_field}")
                            if cap <= 0:
                                raise ValueError(f"limits.{limit_field} must be positive")
                            setattr(config.limits, limit_field, cap)
                        else:
                            raise ValueError(f"limits.{limit_field} must be a positive number")

            memory_answers = plan.answers.get("memory", {})
            if isinstance(memory_answers, dict):
                if "enable_session_history" in memory_answers:
                    value = memory_answers["enable_session_history"]
                    if not isinstance(value, bool):
                        raise ValueError("memory.enable_session_history must be a boolean")
                    config.memory.enable_session_history = value
                if "enable_semantic_memory" in memory_answers:
                    value = memory_answers["enable_semantic_memory"]
                    if not isinstance(value, bool):
                        raise ValueError("memory.enable_semantic_memory must be a boolean")
                    config.memory.enable_semantic_memory = value
            elif plan.enable_memory:
                config.memory.enable_session_history = True
                config.memory.enable_semantic_memory = True

            integrations = plan.answers.get("integrations", {})
            if isinstance(integrations, dict):
                for cap_id in sorted(integrations.keys() & config.capabilities.keys()):
                    cap_answer = integrations[cap_id]
                    cap_state = config.capabilities[cap_id]
                    if isinstance(cap_answer, dict):
                        if "enabled" in cap_answer:
                            enabled = cap_answer["enabled"]
                            if not isinstance(enabled, bool):
                                raise ValueError(f"integrations.{cap_id}.enabled must be a boolean")
                            cap_state.enabled = enabled
                        if "configured" in cap_answer:
                            configured = cap_answer["configured"]
                            if not isinstance(configured, bool):
                                raise ValueError(
                                    f"integrations.{cap_id}.configured must be a boolean"
                                )
                            cap_state.configured = configured
                    else:
                        if not isinstance(cap_answer, bool):
                            raise ValueError(f"integrations.{cap_id} must be a boolean")
                        cap_state.enabled = cap_answer

        for cap_id in integrations if isinstance(integrations, dict) else ():
            if cap_id in config.capabilities and config.capabilities[cap_id].enabled:
                install_optional_skill_pack(cap_id)

        # Setup leaves the permissions file alone unless the user chose something in it, but
        # the first `hachi run` needs one, or it asks the user again.
        has_permissions = self.paths.permissions_file.exists()
        if safety_tier is not None or custom_paths is not None or not has_permissions:
            save_permission_tier(config.permissions.tier, custom_paths, paths=self.paths)

        state = self.resume_state()
        state.selected_tier = plan.tier
        state.setup_version = max(state.setup_version, 1)
        for step in plan.steps:
            if (
                step in {"provider", "safety", "memory", "integrations", "advanced", "finish"}
                and step not in state.completed_steps
            ):
                state.completed_steps.append(step)
        self.save_state(state)

        return plan
