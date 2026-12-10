"""Talk to an OAuth provider: the authorize URL, and code, refresh, and revoke requests."""

from __future__ import annotations

import logging
import time
import urllib.parse
from typing import TYPE_CHECKING, Any

import httpx

from hachi.integrations.oauth_flow._stores import redirect_uri

if TYPE_CHECKING:
    from hachi.integrations.connector_registry import (
        ConnectorDef,
    )

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# OAuth flow helpers
# ---------------------------------------------------------------------------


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
        except (ValueError, AttributeError, RecursionError):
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
    except Exception:  # noqa: BLE001 - revocation is best-effort
        # Revocation is best-effort: log but do not propagate.
        _log.debug(
            "Token revocation failed for connector=%s (best-effort)", connector.id, exc_info=True
        )
