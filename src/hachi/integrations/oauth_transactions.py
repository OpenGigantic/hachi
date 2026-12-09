"""OAuth state, token storage, and provider requests."""

from __future__ import annotations

import json
import logging
import secrets
import time
import urllib.parse
from typing import Any

import httpx

from hachi.core.config import read_env
from hachi.core.security import SecretStore, create_default_secret_store
from hachi.integrations.connector_registry import ConnectorDef

_log = logging.getLogger(__name__)

_DEFAULT_REDIRECT_BASE = "http://localhost:8787"
_CALLBACK_PATH = "/integrations/oauth/callback"
_STATE_TTL_SECONDS = 600  # 10 minutes


def _redirect_base() -> str:
    """Return the configured redirect base URL (no trailing slash)."""
    base = read_env("HACHI_OAUTH_REDIRECT_BASE", _DEFAULT_REDIRECT_BASE).rstrip("/")
    return base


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

_TOKEN_KEY_PREFIX = "oauth2."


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
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return None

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


def _build_authorize_url(connector: ConnectorDef, state: str) -> str:
    """Build the provider authorize URL with all required parameters.

    Args:
        connector: The :class:`ConnectorDef` for the provider.
        state: CSRF state token to embed in the URL.

    Returns:
        Full authorization URL string.
    """
    params: dict[str, str] = {
        "client_id": connector.client_id() or "",
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "state": state,
    }
    if connector.default_scopes:
        params["scope"] = " ".join(connector.default_scopes)
    if connector.needs_offline:
        params.setdefault("access_type", "offline")
    # Provider-specific extras (access_type, prompt, owner, …)
    params.update(connector.extra_auth_params)

    qs: str = str(urllib.parse.urlencode(params))
    return str(connector.authorize_url) + "?" + qs

def _exchange_code(
    connector: ConnectorDef,
    code: str,
) -> dict[str, Any]:
    """Exchange an authorization code for tokens at the provider's token endpoint.

    Uses ``httpx`` for the POST request.  Raises ``RuntimeError`` on failure,
    including provider-supplied error descriptions.

    SECURITY: never logs the response body; only logs connector id on error.

    Args:
        connector: The :class:`ConnectorDef` describing the provider.
        code: The authorization code from the callback.

    Returns:
        Parsed token response dict (access_token, token_type, etc.)

    Raises:
        RuntimeError: On HTTP error or non-JSON response.
    """
    payload: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(),
        "client_id": connector.client_id() or "",
    }
    secret = connector.client_secret()
    if secret:
        payload["client_secret"] = secret

    # Notion uses HTTP Basic auth for token exchange instead of a form body.
    auth = None
    headers: dict[str, str] = {"Accept": "application/json"}
    if connector.id == "notion":
        import base64

        cred = base64.b64encode(f"{connector.client_id() or ''}:{secret or ''}".encode()).decode()
        auth = None
        headers["Authorization"] = f"Basic {cred}"
        headers["Notion-Version"] = "2022-06-28"

    # GitHub requires Accept: application/json to get JSON back.
    if connector.id == "github":
        headers["Accept"] = "application/json"

    try:
        resp = httpx.post(connector.token_url, data=payload, headers=headers, auth=auth)
    except httpx.RequestError as exc:
        raise RuntimeError(f"Network error contacting {connector.id} token endpoint") from exc

    if not resp.is_success:
        detail = ""
        try:
            body = resp.json()
            err = body.get("error", "")
            desc = body.get("error_description", "")
            detail = f"{err}: {desc}".strip(": ") if (err or desc) else resp.text[:200]
        except Exception:
            detail = resp.text[:200]
        # Log only connector id and status. Never log the response body wholesale.
        _log.error(
            "Token exchange failed for connector=%s status=%d", connector.id, resp.status_code
        )
        raise RuntimeError(
            f"Token exchange failed for {connector.name} (HTTP {resp.status_code}): {detail}"
        )

    try:
        data: dict[str, Any] = resp.json()
    except Exception as exc:
        raise RuntimeError(
            f"Token endpoint for {connector.name} returned non-JSON response"
        ) from exc

    # Normalize: compute expires_at from expires_in if present.
    if "expires_in" in data and "expires_at" not in data:
        data["expires_at"] = time.time() + int(data["expires_in"])

    return data

def _refresh_token(connector: ConnectorDef, token_data: dict[str, Any]) -> dict[str, Any]:
    """Attempt to refresh an expired access token using the refresh token.

    Returns an updated token dict (merged with old data to preserve refresh_token).
    Raises RuntimeError on failure.
    """
    refresh = token_data.get("refresh_token")
    if not refresh:
        raise RuntimeError(f"No refresh token stored for {connector.name}")

    payload: dict[str, str] = {
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": connector.client_id() or "",
    }
    secret = connector.client_secret()
    if secret:
        payload["client_secret"] = secret

    headers = {"Accept": "application/json"}
    try:
        resp = httpx.post(connector.token_url, data=payload, headers=headers)
    except httpx.RequestError as exc:
        raise RuntimeError(f"Network error refreshing {connector.name} token") from exc

    if not resp.is_success:
        _log.warning(
            "Token refresh failed for connector=%s status=%d", connector.id, resp.status_code
        )
        raise RuntimeError(f"Token refresh failed for {connector.name} (HTTP {resp.status_code})")

    try:
        new_data: dict[str, Any] = resp.json()
    except Exception as exc:
        raise RuntimeError(f"Non-JSON response from {connector.name} token refresh") from exc

    # Merge: some providers omit the refresh_token in the refresh response.
    merged = {**token_data, **new_data}
    if "expires_in" in new_data:
        merged["expires_at"] = time.time() + int(new_data["expires_in"])
    return merged

def _revoke_token(connector: ConnectorDef, token_data: dict[str, Any]) -> None:
    """Attempt to revoke the access token at the provider.  Best-effort: errors are logged."""
    if not connector.revoke_url:
        return

    access_token = token_data.get("access_token", "")
    if not access_token:
        return

    try:
        if connector.id == "google":
            httpx.post(connector.revoke_url, params={"token": access_token})
        elif connector.id == "slack":
            httpx.post(
                connector.revoke_url,
                data={"token": access_token},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        elif connector.id == "discord":
            client_id = connector.client_id() or ""
            client_secret = connector.client_secret() or ""
            httpx.post(
                connector.revoke_url,
                data={"token": access_token},
                auth=(client_id, client_secret),
            )
    except Exception:
        # Revocation is best-effort: log but do not propagate.
        _log.debug("Token revocation failed for connector=%s (best-effort)", connector.id)
