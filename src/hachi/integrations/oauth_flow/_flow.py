"""The OAuth flow: start it, handle the provider's callback, and disconnect."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from hachi.core.security import delete_each
from hachi.integrations.connector_registry import (
    get_connector,
)
from hachi.integrations.oauth import OAuthManager
from hachi.integrations.oauth_flow._provider import (
    _build_authorize_url,
    _exchange_code,
    _pick_token_to_revoke,
    _refresh_token,
    _revoke_token,
)
from hachi.integrations.oauth_flow._stores import OAuthTokenStore, _state_store, _token_store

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


def revoke_saved_tokens(
    connector_id: str, web_tokens: OAuthTokenStore, agent_tokens: OAuthManager
) -> tuple[int | None, ...]:
    """Ask the provider to revoke every token that is saved for a connector.

    The web UI and ``hachi google-auth`` each save a token of their own. A token that is in
    both places is sent once, because the provider would refuse it the second time.

    Args:
        connector_id: Connector slug.
        web_tokens: The tokens that the web UI saved.
        agent_tokens: The tokens that ``hachi google-auth`` and the tools saved.

    Returns:
        The HTTP status of each answer, or None for a request without one.
        Empty if no token is saved or the provider can't revoke one.

    Raises:
        ValueError: If the connector is unknown.
    """
    connector = get_connector(connector_id)
    if connector is None:
        raise ValueError(f"Unknown connector: {connector_id!r}")
    if not connector.revoke_url:
        return ()
    saved = (agent_tokens.get_own_token(connector_id), web_tokens.load(connector_id))
    tokens = dict.fromkeys(_pick_token_to_revoke(connector, data) for data in saved if data)
    return tuple(_revoke_token(connector, token) for token in tokens if token)


def delete_saved_tokens(
    connector_id: str, web_tokens: OAuthTokenStore, agent_tokens: OAuthManager
) -> None:
    """Delete the tokens of a connector that the web UI saved, and those of the agent.

    Raises:
        KeyStoreError: A token wasn't deleted, or a copy is left. The others are gone.
    """
    deletions = {"web": web_tokens.delete, "agent": agent_tokens.delete_token}
    delete_each(deletions, lambda owner: deletions[owner](connector_id))


def oauth_disconnect(connector_id: str) -> dict[str, Any]:
    """Delete the stored tokens for a connector, and ask the provider to revoke them.

    The tokens are deleted also when the provider doesn't confirm, which is logged.

    Args:
        connector_id: Connector slug.

    Returns:
        ``{"connected": False, "connector_id": "<id>"}``

    Raises:
        ValueError: If the connector is unknown.
    """
    agent_tokens = OAuthManager()
    answers = revoke_saved_tokens(connector_id, _token_store, agent_tokens)
    if any(status != httpx.codes.OK for status in answers):
        _log.warning("The access may not have ended at the provider: connector=%s", connector_id)

    delete_saved_tokens(connector_id, _token_store, agent_tokens)
    _log.info("OAuth2 tokens deleted for connector=%s", connector_id)
    return {"connected": False, "connector_id": connector_id}


def refresh_oauth_token(connector_id: str, token_data: dict[str, Any]) -> dict[str, Any]:
    """Refresh an expiring OAuth2 token for a registered connector.

    Args:
        connector_id: Connector slug (e.g. ``"gitlab"``).
        token_data: Stored token dictionary containing a ``refresh_token``.

    Returns:
        Updated token dictionary merged with preserved fields.

    Raises:
        ValueError: If the connector is not registered.
        RuntimeError: If the refresh request fails.
    """
    connector = get_connector(connector_id)
    if connector is None:
        raise ValueError(f"Unknown connector: {connector_id!r}")
    return _refresh_token(connector, token_data)
