"""Where an OAuth flow keeps its state: the redirect URI, pending states, and tokens."""

from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any

from hachi.core.config import read_env
from hachi.core.security import SecretStore, create_default_secret_store

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# OAuth redirect base.  The callback path is always /integrations/oauth/callback.
_DEFAULT_REDIRECT_BASE = "http://localhost:8787"
_CALLBACK_PATH = "/integrations/oauth/callback"
_STATE_TTL_SECONDS = 600  # 10 minutes


def _redirect_base() -> str:
    """Return the configured redirect base URL (no trailing slash)."""
    return read_env("HACHI_OAUTH_REDIRECT_BASE", _DEFAULT_REDIRECT_BASE).rstrip("/")


def redirect_uri() -> str:
    """Return the full OAuth redirect URI the provider should redirect to."""
    return f"{_redirect_base()}{_CALLBACK_PATH}"


# ---------------------------------------------------------------------------
# State store (in-memory, single-process)
# ---------------------------------------------------------------------------


class _StateEntry:
    """A pending OAuth state entry with TTL."""

    __slots__ = ("connector_id", "expires_at")

    def __init__(self, connector_id: str, ttl: int = _STATE_TTL_SECONDS) -> None:
        self.connector_id = connector_id
        self.expires_at: float = time.monotonic() + ttl

    def is_valid(self) -> bool:
        return time.monotonic() < self.expires_at


class OAuthStateStore:
    """Thread-safe, in-memory store for pending OAuth state tokens.

    Each state is single-use and expires after ``_STATE_TTL_SECONDS`` seconds.
    A lightweight sweep removes stale entries on every ``create`` call so the
    dict doesn't grow unbounded (bounded by concurrent active OAuth flows * TTL).
    """

    def __init__(self) -> None:
        import threading

        self._states: dict[str, _StateEntry] = {}
        self._lock = threading.Lock()

    def create(self, connector_id: str) -> str:
        """Generate a new random state token and record it.

        Args:
            connector_id: The connector this state is associated with.

        Returns:
            The generated state string (URL-safe base64, 256-bit entropy).
        """
        state = secrets.token_urlsafe(32)
        with self._lock:
            # Sweep stale entries to keep memory bounded.
            self._states = {k: v for k, v in self._states.items() if v.is_valid()}
            self._states[state] = _StateEntry(connector_id)
        return state

    def consume(self, state: str) -> str | None:
        """Validate and consume a state token.

        If the state is unknown or expired, returns ``None``.
        On success the state is removed (single-use) and the connector id returned.

        Args:
            state: The state value from the OAuth callback query string.

        Returns:
            The connector id if valid, ``None`` otherwise.
        """
        with self._lock:
            entry = self._states.pop(state, None)
        if entry is None or not entry.is_valid():
            return None
        return entry.connector_id


# Module-level singleton used by the FastAPI routes.
_state_store = OAuthStateStore()


# ---------------------------------------------------------------------------
# Token storage
# ---------------------------------------------------------------------------

_TOKEN_KEY_PREFIX = "oauth2."  # noqa: S105 - a store key prefix, not a secret


def _token_key(connector_id: str) -> str:
    return f"{_TOKEN_KEY_PREFIX}{connector_id}"


class OAuthTokenStore:
    """Read/write OAuth2 tokens from the app's existing SecretStore.

    Tokens are stored as JSON-serialized dicts containing at minimum:
      ``access_token``, ``token_type``, ``expires_at`` (Unix timestamp),
      and optionally ``refresh_token``, ``scope``.

    Never logs token values.
    """

    def __init__(self, secret_store: SecretStore | None = None) -> None:
        self._store = secret_store or create_default_secret_store()

    def load(self, connector_id: str) -> dict[str, Any] | None:
        """Return parsed token dict for connector, or None if absent/corrupt."""
        raw = self._store.get(_token_key(connector_id))
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            _log.warning("Stored OAuth token for connector=%s is not valid JSON", connector_id)
            return None
        return data if isinstance(data, dict) else None

    def save(self, connector_id: str, token_data: dict[str, Any]) -> None:
        """Persist token data for connector.  Never logs token values.

        Args:
            connector_id: Connector slug (e.g. ``"google"``).
            token_data: Parsed token response dict.
        """
        key = _token_key(connector_id)
        self._store.set(
            key,
            json.dumps(token_data),
            metadata={"name": key, "labels": {"provider": connector_id, "type": "oauth2"}},
        )

    def delete(self, connector_id: str) -> None:
        """Remove stored tokens for connector."""
        self._store.delete(_token_key(connector_id))

    def is_connected(self, connector_id: str) -> bool:
        """Return True iff a token is stored (does not validate expiry)."""
        return self.load(connector_id) is not None


# Module-level singleton.
_token_store = OAuthTokenStore()
