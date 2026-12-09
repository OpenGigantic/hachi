"""OAuth 2.0 authorization-code flow for the Hachi gateway.

This module implements the server-side OAuth 2.0 authorization-code flow
that the frontend's integration settings screen drives via browser popups.

Flow summary
------------
1. Frontend calls ``POST /integrations/{id}/oauth/start``
   → server generates a random ``state`` token, builds the provider's
     authorize URL, stores {state → connector_id} with a 10-minute TTL,
     returns ``{"authorization_url": "..."}`` to the frontend.

2. Frontend opens the URL in a popup window.  The user grants consent.
   Provider redirects the popup to ``GET /integrations/oauth/callback?code=...&state=...``.

3. Callback handler:
   - Validates ``state`` (CSRF defense) and rejects unknown / expired states.
   - Validates ``connector_id`` against the registry.
   - Exchanges ``code`` for tokens at the provider's ``token_url`` via ``httpx``.
   - Stores tokens via the existing ``SecretStore`` (keyring / encrypted-file).
   - Returns a tiny HTML page that postMessages to the opener and closes itself.

4. Frontend calls ``POST /integrations/{id}/disconnect``
   → revokes the token at the provider (best-effort) and deletes stored tokens.

Security
--------
- ``state`` is generated with ``secrets.token_urlsafe(32)`` (256 bits of entropy).
- State is stored in a process-local dict with a 10-minute TTL.  Expired or
  unknown state → HTTP 400.  Each state is single-use (deleted on first use).
- Connector id is validated against the registry before any processing.
- Tokens are NEVER logged.  Only the connector id is reflected in HTML output.
- The callback HTML only emits a fixed postMessage payload. No query param
  values are interpolated into the HTML to prevent XSS.
- ``httpx`` is used for all HTTP calls (no ``requests``, no ``subprocess``).

Token storage
-------------
Tokens are serialized to JSON and stored under the key
    ``oauth2.<connector_id>``
using the existing ``SecretStore`` (``create_default_secret_store()``),
which tries the OS keyring (Windows Credential Manager / macOS Keychain /
Linux Secret Service) and falls back to Fernet-encrypted file storage.

Configuration
-------------
- ``HACHI_OAUTH_REDIRECT_BASE``: base URL the gateway is reachable at for the
  OAuth redirect.  Default: ``http://localhost:8787``.  The provider's OAuth app
  must have ``<base>/integrations/oauth/callback`` registered as an allowed
  redirect URI.
"""

from __future__ import annotations

import logging
from typing import Any

from hachi.core.config import read_env
from hachi.core.security import CredentialVault
from hachi.integrations.connector_registry import (
    OAUTH2_CLIENT_ID_ALIASES,
    ConnectorDef,
    get_connector,
)
from hachi.integrations.oauth_transactions import (
    OAuthStateStore,
    OAuthTokenStore,
    _StateEntry,
    _build_authorize_url,
    _exchange_code,
    _refresh_token,
    _revoke_token,
    _state_store,
    _token_store,
    redirect_uri,
)

__all__ = [
    "OAuthStateStore",
    "OAuthTokenStore",
    "all_connector_statuses",
    "clear_apikey_credentials",
    "connector_status",
    "get_apikey_credential",
    "is_apikey_connector_configured",
    "oauth_callback",
    "oauth_disconnect",
    "oauth_start",
    "redirect_uri",
    "store_apikey_credential",
    "_StateEntry",
    "_apikey_vault_key",
    "_state_store",
    "_token_store",
]

_log = logging.getLogger(__name__)


_APIKEY_PREFIX = "apikey."


def _apikey_vault_key(connector_id: str, field_key: str) -> str:
    """Compute the vault storage key for a single apikey credential field.

    Convention: ``apikey.<connector_id>.<field_key>``
    This namespace is separate from OAuth2 tokens (``oauth2.*``) so the two
    never collide, even if a connector changes auth_type in the future.

    Args:
        connector_id: Connector slug (e.g. ``"telegram"``).
        field_key: Credential field key (e.g. ``"telegram_bot_token"``).

    Returns:
        Vault storage key string.
    """
    return f"{_APIKEY_PREFIX}{connector_id}.{field_key}"


def store_apikey_credential(connector_id: str, field_key: str, value: str) -> None:
    """Persist a single apikey credential field for a connector.

    Args:
        connector_id: Connector slug.
        field_key: The ``key`` from the connector's :attr:`credential_fields`.
        value: The credential value to store.  Must be non-empty.

    Raises:
        ValueError: If ``value`` is empty or ``field_key`` is blank.
    """
    if not field_key:
        raise ValueError("field_key must be non-empty")
    if not value:
        raise ValueError(f"Credential value for {field_key!r} must be non-empty")

    vault = CredentialVault()
    vault.set_token(_apikey_vault_key(connector_id, field_key), value)
    _log.debug("Stored apikey credential connector=%s field=%s", connector_id, field_key)


def get_apikey_credential(connector_id: str, field_key: str) -> str | None:
    """Retrieve a stored apikey credential field value.

    Args:
        connector_id: Connector slug.
        field_key: Credential field key.

    Returns:
        The stored value, or ``None`` if absent.
    """
    vault = CredentialVault()
    try:
        val = vault.get_token(_apikey_vault_key(connector_id, field_key))
        return str(val) if val is not None else None
    except Exception:
        return None


def clear_apikey_credentials(connector_id: str) -> None:
    """Remove all stored apikey credentials for a connector.

    Iterates over the connector's declared ``credential_fields`` and deletes
    each from the vault.  Missing keys are silently skipped.

    Args:
        connector_id: Connector slug.
    """
    connector = get_connector(connector_id)
    if connector is None:
        return

    vault = CredentialVault()
    for field in connector.credential_fields:
        vault_key = _apikey_vault_key(connector_id, field["key"])
        try:
            vault.delete_token(vault_key)
        except Exception:
            pass  # Already absent: no-op
    _log.info("Cleared apikey credentials for connector=%s", connector_id)


def _env_value_for_field(connector_id: str, field_key: str) -> str | None:
    """Check the conventional env var for a credential field.

    The convention (field_key uppercased) matches what :mod:`hachi.channels.whatsapp`
    and :mod:`hachi.channels.telegram_setup` read from ``os.environ``.

    Args:
        connector_id: Connector slug (unused but kept for future disambiguation).
        field_key: Credential field key.

    Returns:
        The env var value, or ``None`` if not set.
    """
    env_var = field_key.upper()
    return read_env(env_var) or None


def _oauth2_credential_source(connector: ConnectorDef) -> str | None:
    """Return where the OAuth2 client-id credential was found.

    Checks the same resolution order as :meth:`ConnectorDef.client_id`:
    canonical env var first, then any registered legacy alias.

    Args:
        connector: The :class:`ConnectorDef` to inspect.

    Returns:
        ``"env"`` when a client id is found in any env var, ``None`` otherwise.
        (OAuth2 credentials never live in the vault; they come only from env.)
    """
    if connector.client_id_env and read_env(connector.client_id_env):
        return "env"
    alias_pair = OAUTH2_CLIENT_ID_ALIASES.get(connector.id)
    if alias_pair and alias_pair[0] and read_env(alias_pair[0]):
        return "env"
    return None


def _apikey_credential_source(connector_id: str) -> str | None:
    """Return where the first required apikey credential was found.

    Checks vault then env for each required field, in the same order as
    :func:`is_apikey_connector_configured`.

    Args:
        connector_id: Connector slug.

    Returns:
        ``"vault"`` when the first satisfied required field came from the vault,
        ``"env"`` when it came from an environment variable, ``None`` when no
        required field is satisfied (i.e. the connector is not configured).
    """
    connector = get_connector(connector_id)
    if connector is None or connector.auth_type != "apikey":
        return None
    required_keys = connector.required_credential_keys()
    if not required_keys:
        return None
    for field_key in required_keys:
        vault_val = get_apikey_credential(connector_id, field_key)
        if vault_val:
            return "vault"
        env_val = _env_value_for_field(connector_id, field_key)
        if env_val:
            return "env"
    return None


def is_apikey_connector_configured(connector_id: str) -> bool:
    """Return True iff all required (non-optional) credential fields are present.

    A field is considered present when:
    - Its value exists in the credential vault, OR
    - The conventional environment variable (field_key uppercased) is set.

    Args:
        connector_id: Connector slug.

    Returns:
        ``True`` when every required field has a value; ``False`` otherwise.
        Returns ``False`` for unknown connectors or connectors with no fields.
    """
    connector = get_connector(connector_id)
    if connector is None or connector.auth_type != "apikey":
        return False

    required_keys = connector.required_credential_keys()
    if not required_keys:
        # No required fields: consider it "configured" (e.g. legacy connectors).
        return True

    for field_key in required_keys:
        vault_val = get_apikey_credential(connector_id, field_key)
        env_val = _env_value_for_field(connector_id, field_key)
        if not (vault_val or env_val):
            return False
    return True


# ---------------------------------------------------------------------------
# OAuth flow helpers
# ---------------------------------------------------------------------------










# ---------------------------------------------------------------------------
# Public OAuth flow API
# ---------------------------------------------------------------------------


def oauth_start(connector_id: str) -> dict[str, str]:
    """Begin the OAuth2 flow for the given connector.

    Validates that the connector exists and is configured (client creds in env),
    generates a CSRF state token, and returns the provider's authorize URL.

    Args:
        connector_id: Connector slug (e.g. ``"google"``).

    Returns:
        ``{"authorization_url": "<url>"}``

    Raises:
        ValueError: If the connector is unknown.
        LookupError: If the connector's client credentials are not in env
            (caller should return HTTP 409).
    """
    connector = get_connector(connector_id)
    if connector is None:
        raise ValueError(f"Unknown connector: {connector_id!r}")
    if connector.auth_type != "oauth2":
        raise ValueError(f"Connector {connector_id!r} does not use OAuth2")
    if not connector.is_configured():
        raise LookupError(
            f"OAuth2 client credentials for {connector.name!r} are not configured on this "
            f"machine. Set the env vars {connector.client_id_env!r} "
            f"(and optionally {connector.client_secret_env!r}) then restart the gateway."
        )
    state = _state_store.create(connector_id)
    url = _build_authorize_url(connector, state)
    return {"authorization_url": url}


def oauth_callback(code: str, state: str) -> tuple[str, bool, str]:
    """Handle the OAuth2 callback: validate state, exchange code, store tokens.

    Args:
        code: Authorization code from the provider.
        state: CSRF state token from the provider redirect.

    Returns:
        A ``(connector_id, ok, error_message)`` triple.
        ``ok=True`` means tokens were stored successfully.
        ``error_message`` is empty when ``ok=True``.
    """
    connector_id = _state_store.consume(state)
    if connector_id is None:
        return ("", False, "Invalid or expired state parameter. Please start the OAuth flow again.")

    connector = get_connector(connector_id)
    if connector is None:
        return (connector_id, False, f"Connector {connector_id!r} no longer registered.")

    try:
        token_data = _exchange_code(connector, code)
    except RuntimeError as exc:
        return (connector_id, False, str(exc))

    _token_store.save(connector_id, token_data)
    _log.info("OAuth2 tokens stored for connector=%s", connector_id)
    return (connector_id, True, "")


def oauth_disconnect(connector_id: str) -> dict[str, Any]:
    """Revoke and delete stored tokens for a connector.

    Args:
        connector_id: Connector slug.

    Returns:
        ``{"connected": False, "connector_id": "<id>"}``

    Raises:
        ValueError: If the connector is unknown.
    """
    connector = get_connector(connector_id)
    if connector is None:
        raise ValueError(f"Unknown connector: {connector_id!r}")

    # Best-effort revocation.
    token_data = _token_store.load(connector_id)
    if token_data is not None and connector.revoke_url:
        _revoke_token(connector, token_data)

    _token_store.delete(connector_id)
    _log.info("OAuth2 tokens deleted for connector=%s", connector_id)
    return {"connected": False, "connector_id": connector_id}


def connector_status(connector_id: str) -> dict[str, Any]:
    """Return status fields for a single connector.

    No network calls. Only checks env vars and stored token/vault presence.

    For ``apikey`` connectors the ``configured`` flag is ``True`` when all
    required credential fields are present (vault or env).  The ``connected``
    flag mirrors ``configured`` for apikey connectors (no separate token state).

    For ``oauth2`` connectors, ``configured`` means client creds are in env and
    ``connected`` means a real token is stored.

    Also returns ``credential_fields`` from the registry so the UI can render
    the appropriate credential form without a separate registry lookup.

    The ``source`` field (contract C-CREDSOURCE) indicates where the satisfying
    credential was found:
    - ``"env"``: satisfied by an environment variable (canonical or alias).
    - ``"vault"``: satisfied by the credential vault (apikey connectors only).
    - ``null``: connector is not configured / no credential found.

    Args:
        connector_id: Connector slug.

    Returns:
        Dict with ``auth_type``, ``configured``, ``connected``, ``status``,
        ``source``, and ``credential_fields``.
    """
    connector = get_connector(connector_id)
    if connector is None:
        return {
            "auth_type": "none",
            "configured": False,
            "connected": False,
            "status": "unknown",
            "source": None,
            "credential_fields": [],
        }

    # Bug 2: tri-state for connectors backed by an optional Python package.
    # Check package availability before credential presence so "unavailable"
    # (package missing) is distinct from "disconnected" (package present, no key).
    package_installed: bool | None = None
    if connector_id == "tavily":
        import importlib.util

        package_installed = importlib.util.find_spec("tavily") is not None

    if connector.auth_type == "oauth2":
        connected = _token_store.is_connected(connector_id)
        configured = connector.is_configured()
        status = "connected" if connected else ("configured" if configured else "disconnected")
        source: str | None = _oauth2_credential_source(connector) if configured else None
    elif connector.auth_type == "apikey":
        configured = is_apikey_connector_configured(connector_id)
        connected = configured  # apikey connectors are "connected" when all creds are present
        if package_installed is False:
            # Package not installed: override status so UI shows install guidance,
            # not a dead-end key-entry form.
            status = "unavailable"
            connected = False
        else:
            status = "connected" if configured else "disconnected"
        source = _apikey_credential_source(connector_id) if configured else None
    else:
        configured = False
        connected = False
        status = "disconnected"
        source = None

    result: dict[str, Any] = {
        "auth_type": connector.auth_type,
        "configured": configured,
        "connected": connected,
        "status": status,
        "source": source,
        "credential_fields": list(connector.credential_fields),
    }
    if package_installed is not None:
        result["package_installed"] = package_installed
    return result


def all_connector_statuses() -> list[dict[str, Any]]:
    """Return status dicts for all registered connectors.

    No network calls.  Fast enough for the integrations list endpoint.
    Includes ``credential_fields`` for each connector so the UI can render
    the appropriate credential form without a separate round-trip.
    """
    from hachi.integrations.connector_registry import list_connectors

    result: list[dict[str, Any]] = []
    for conn in list_connectors():
        base = connector_status(conn.id)
        result.append(
            {
                "id": conn.id,
                "name": conn.name,
                "category": conn.category,
                **base,
            }
        )
    return result


# ---------------------------------------------------------------------------
# HTML helpers for the callback page
# ---------------------------------------------------------------------------


def _callback_html_ok(connector_id: str) -> str:
    """Return the success HTML page.

    The connector_id is safe to embed: it is sourced from the server-side
    state store (not the query string) and must be a known registry slug.
    """
    # Escape just in case (should only ever be an alphanumeric slug).
    safe_id = connector_id.replace('"', "").replace("'", "").replace("<", "").replace(">", "")
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Connected</title></head>
<body style="font-family:sans-serif;text-align:center;margin-top:60px;">
<h2 style="color:#4CAF50;">Connected successfully!</h2>
<p>You can close this window and return to Hachi.</p>
<script>
try {{
  window.opener && window.opener.postMessage(
    {{ type: "hachi_oauth_done", id: "{safe_id}", ok: true }},
    "*"
  );
}} catch(_) {{}}
window.close();
</script>
</body>
</html>
"""


def _callback_html_error(connector_id: str, message: str) -> str:
    """Return the error HTML page.

    Neither connector_id nor message is interpolated raw; both are sanitized.
    The message is displayed to the user but NOT injected into the postMessage
    payload to avoid any reflected-XSS vector.
    """
    safe_id = connector_id.replace('"', "").replace("'", "").replace("<", "").replace(">", "")
    # Sanitize for HTML display only: escape <, >, &, "
    safe_msg = (
        message.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Connection failed</title></head>
<body style="font-family:sans-serif;text-align:center;margin-top:60px;">
<h2 style="color:#F44336;">Connection failed</h2>
<p>{safe_msg}</p>
<p style="margin-top:24px;"><a href="javascript:window.close()">Close this window</a></p>
<script>
try {{
  window.opener && window.opener.postMessage(
    {{ type: "hachi_oauth_done", id: "{safe_id}", ok: false,
       message: "OAuth error. See Hachi integrations settings." }},
    "*"
  );
}} catch(_) {{}}
</script>
</body>
</html>
"""
