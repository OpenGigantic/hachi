"""The OAuth flow: start it, handle the provider's callback, and disconnect."""

from __future__ import annotations

import logging
from typing import Any

from hachi.integrations.connector_registry import (
    get_connector,
)
from hachi.integrations.oauth_flow._provider import (
    _build_authorize_url,
    _exchange_code,
    _revoke_token,
)
from hachi.integrations.oauth_flow._stores import _state_store, _token_store

_log = logging.getLogger(__name__)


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
