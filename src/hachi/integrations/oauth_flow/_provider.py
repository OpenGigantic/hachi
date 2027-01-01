"""Talk to an OAuth provider: the authorize URL, and code, refresh, and revoke requests."""

from __future__ import annotations

import logging
import time
import urllib.parse
from typing import TYPE_CHECKING, Any

import httpx

from hachi.core.config import read_env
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
    scopes = _resolve_scopes(connector)
    if scopes:
        params["scope"] = " ".join(scopes)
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

    data = _validate_token_payload(connector, data)

    # Normalize: compute expires_at from expires_in if present.
    if "expires_in" in data and "expires_at" not in data:
        data["expires_at"] = time.time() + int(data["expires_in"])

    return data


def _resolve_scopes(connector: ConnectorDef) -> list[str]:
    """Return OAuth scopes for a connector, honoring explicit GitHub scope opt-in."""
    if connector.id == "github":
        raw = read_env("HACHI_OAUTH_GITHUB_SCOPES") or ""
        custom = [part for part in raw.replace(",", " ").split() if part]
        if custom:
            return custom
    return list(connector.default_scopes)


def _validate_token_payload(connector: ConnectorDef, data: dict[str, Any]) -> dict[str, Any]:
    """Reject provider OAuth error payloads returned with HTTP 200 (such as GitHub)."""
    if not isinstance(data, dict):
        raise RuntimeError(f"Token endpoint for {connector.name} returned an invalid payload")
    err = data.get("error")
    if err:
        desc = data.get("error_description") or ""
        detail = f"{err}: {desc}".strip(": ")
        _log.error("Token exchange returned OAuth error for connector=%s", connector.id)
        raise RuntimeError(f"Token exchange failed for {connector.name}: {detail}")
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


def _pick_token_to_revoke(connector: ConnectorDef, token_data: dict[str, Any]) -> str:
    """Return the token that ends the access when it's revoked, or "" if there is none.

    Google refuses an access token that has expired, which is most of the time.
    Its refresh token doesn't expire that way, and revoking it ends the whole access.
    """
    refresh_token = token_data.get("refresh_token") if connector.id == "google" else None
    return str(refresh_token or token_data.get("access_token") or "")


def _revoke_token(connector: ConnectorDef, token: str) -> int | None:
    """Ask the provider to revoke *token*, and return the HTTP status of its answer.

    The token goes into the request body, because ``httpx`` logs the address of a request.

    Returns:
        The status, or None if no answer came. Slack also refuses with status 200.
    """
    response: httpx.Response | None = None
    try:
        if connector.id == "google":
            response = httpx.post(connector.revoke_url, data={"token": token})
        elif connector.id == "slack":
            response = httpx.post(
                connector.revoke_url,
                data={"token": token},
                headers={"Authorization": f"Bearer {token}"},
            )
        elif connector.id == "discord":
            client_id = connector.client_id() or ""
            client_secret = connector.client_secret() or ""
            response = httpx.post(
                connector.revoke_url,
                data={"token": token},
                auth=(client_id, client_secret),
            )
        elif connector.id == "gitlab":
            client_id = connector.client_id() or ""
            client_secret = connector.client_secret() or ""
            response = httpx.post(
                connector.revoke_url,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "token": token,
                },
            )
    except Exception as exc:  # noqa: BLE001 - the token is deleted here whatever happens there
        # Only the type, because the message can hold a header with the token.
        reason = type(exc).__name__
        _log.debug("No answer to the revocation for connector=%s: %s", connector.id, reason)
    return None if response is None else response.status_code
