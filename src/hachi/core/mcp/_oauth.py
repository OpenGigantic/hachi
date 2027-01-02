"""OAuth 2.1 remote authorization for MCP HTTP and SSE servers."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit

import httpx

from hachi.core.errors import HachiError
from hachi.core.security import create_default_secret_store, validate_outbound_url

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.security import SecretStore

    HttpFetcher = Callable[[str], tuple[int, str]]
    HttpFormPoster = Callable[[str, dict[str, str]], tuple[int, str]]
    HttpJsonPoster = Callable[[str, dict[str, Any]], tuple[int, str]]

_OAUTH_KEY_PREFIX = "mcp_oauth:"
_TOKEN_EXPIRY_LEEWAY_SECONDS = 30.0
_PROTECTED_RESOURCE_WELL_KNOWN = "/.well-known/oauth-protected-resource"
_AUTH_SERVER_WELL_KNOWN = "/.well-known/oauth-authorization-server"


class MCPOAuthError(HachiError):
    """Raised when MCP OAuth 2.1 metadata discovery, registration, or token exchange fails."""

    def __init__(self, detail: str, *, http_status: int = 401) -> None:
        super().__init__(detail, code="mcp.oauth_error", http_status=http_status)


@dataclass(frozen=True)
class ProtectedResourceMetadata:
    """RFC 9728 protected resource metadata returned by a remote MCP server."""

    resource: str
    authorization_servers: tuple[str, ...]
    scopes_supported: tuple[str, ...] = ()


@dataclass(frozen=True)
class AuthorizationServerMetadata:
    """RFC 8414 OAuth 2.1 authorization server metadata."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str | None = None
    code_challenge_methods_supported: tuple[str, ...] = ("S256",)


@dataclass(frozen=True)
class PKCEChallenge:
    """OAuth 2.1 PKCE verifier and S256 challenge pair."""

    code_verifier: str
    code_challenge: str
    method: str = "S256"


@dataclass(frozen=True)
class OAuthAuthorizationRequest:
    """Parameters needed to construct an OAuth 2.1 authorization URL."""

    authorization_endpoint: str
    client_id: str
    redirect_uri: str
    pkce: PKCEChallenge
    state: str
    scope: str = ""
    resource: str = ""


@dataclass(frozen=True)
class OAuthCodeExchangeRequest:
    """Parameters needed to exchange an authorization code for OAuth tokens."""

    token_endpoint: str
    client_id: str
    code: str
    redirect_uri: str
    code_verifier: str
    client_secret: str | None = None
    resource: str = ""


@dataclass(frozen=True)
class MCPOAuthToken:
    """Stored OAuth 2.1 token set for one remote MCP server."""

    access_token: str
    token_type: str = "Bearer"  # noqa: S105 - OAuth 2.1 token scheme label, not a secret
    refresh_token: str | None = None
    expires_at: float | None = None
    scope: str = ""
    token_endpoint: str = ""
    client_id: str = ""

    def is_expired(self, *, now: float | None = None) -> bool:
        """Return True when the token has expired or is within the refresh leeway."""
        if self.expires_at is None:
            return False
        current = time.time() if now is None else now
        return current >= (self.expires_at - _TOKEN_EXPIRY_LEEWAY_SECONDS)

    def to_record(self) -> dict[str, Any]:
        """Serialize token fields for secure storage."""
        return {
            "access_token": self.access_token,
            "token_type": self.token_type,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "scope": self.scope,
            "token_endpoint": self.token_endpoint,
            "client_id": self.client_id,
        }

    @classmethod
    def from_record(cls, raw: dict[str, Any]) -> MCPOAuthToken:
        """Deserialize token fields from secure storage."""
        access = str(raw.get("access_token") or "").strip()
        if not access:
            raise MCPOAuthError("Stored OAuth record is missing access_token.")
        raw_exp = raw.get("expires_at")
        expires_at = float(raw_exp) if isinstance(raw_exp, (int, float)) else None
        raw_refresh = raw.get("refresh_token")
        return cls(
            access_token=access,
            token_type=str(raw.get("token_type") or "Bearer"),
            refresh_token=str(raw_refresh)
            if isinstance(raw_refresh, str) and raw_refresh
            else None,
            expires_at=expires_at,
            scope=str(raw.get("scope") or ""),
            token_endpoint=str(raw.get("token_endpoint") or ""),
            client_id=str(raw.get("client_id") or ""),
        )


def _validate_remote_url(url: str, *, allow_private: bool = False) -> str:
    cleaned = url.strip()
    ok, reason = validate_outbound_url(cleaned, allow_private=allow_private)
    if not ok:
        raise MCPOAuthError(f"Blocked OAuth endpoint URL: {reason}", http_status=400)
    return cleaned


def _origin(url: str) -> str:
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        raise MCPOAuthError(f"Invalid OAuth URL: {url!r}", http_status=400)
    return f"{parts.scheme}://{parts.netloc}"


def _default_get(url: str) -> tuple[int, str]:
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        resp = client.get(url, headers={"Accept": "application/json"})
        return resp.status_code, resp.text


def _default_post_form(url: str, form: dict[str, str]) -> tuple[int, str]:
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        resp = client.post(url, data=form, headers={"Accept": "application/json"})
        return resp.status_code, resp.text


def _default_post_json(url: str, payload: dict[str, Any]) -> tuple[int, str]:
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        resp = client.post(url, json=payload, headers={"Accept": "application/json"})
        return resp.status_code, resp.text


def generate_pkce_challenge() -> PKCEChallenge:
    """Generate a high-entropy OAuth 2.1 PKCE verifier and S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return PKCEChallenge(code_verifier=verifier, code_challenge=challenge, method="S256")


def discover_oauth_metadata(
    server_url: str,
    *,
    fetcher: HttpFetcher | None = None,
    allow_private: bool = False,
) -> tuple[ProtectedResourceMetadata | None, AuthorizationServerMetadata]:
    """Discover RFC 9728 protected-resource and RFC 8414 authorization-server metadata."""
    validated_server = _validate_remote_url(server_url, allow_private=allow_private)
    get = fetcher or _default_get
    server_origin = _origin(validated_server)

    prm: ProtectedResourceMetadata | None = None
    prm_status, prm_body = get(f"{server_origin}{_PROTECTED_RESOURCE_WELL_KNOWN}")
    auth_origin = server_origin
    if prm_status == 200:
        prm_data = _decode_json_object(prm_body, "protected resource metadata")
        servers_raw = prm_data.get("authorization_servers")
        auth_servers = (
            tuple(
                str(item).strip() for item in servers_raw if isinstance(item, str) and item.strip()
            )
            if isinstance(servers_raw, list)
            else ()
        )
        scopes_raw = prm_data.get("scopes_supported")
        scopes = (
            tuple(
                str(item).strip() for item in scopes_raw if isinstance(item, str) and item.strip()
            )
            if isinstance(scopes_raw, list)
            else ()
        )
        prm = ProtectedResourceMetadata(
            resource=str(prm_data.get("resource") or validated_server),
            authorization_servers=auth_servers,
            scopes_supported=scopes,
        )
        if auth_servers:
            auth_origin = _origin(
                _validate_remote_url(auth_servers[0], allow_private=allow_private)
            )

    as_url = f"{auth_origin}{_AUTH_SERVER_WELL_KNOWN}"
    as_status, as_body = get(as_url)
    if as_status != 200:
        raise MCPOAuthError(
            f"OAuth authorization server metadata unavailable at {as_url} (HTTP {as_status}).",
            http_status=502,
        )
    as_data = _decode_json_object(as_body, "authorization server metadata")
    auth_ep = _validate_remote_url(
        str(as_data.get("authorization_endpoint") or ""), allow_private=allow_private
    )
    token_ep = _validate_remote_url(
        str(as_data.get("token_endpoint") or ""), allow_private=allow_private
    )
    reg_raw = as_data.get("registration_endpoint")
    reg_ep = (
        _validate_remote_url(str(reg_raw), allow_private=allow_private)
        if isinstance(reg_raw, str) and reg_raw.strip()
        else None
    )
    methods_raw = as_data.get("code_challenge_methods_supported")
    methods = (
        tuple(str(m) for m in methods_raw if isinstance(m, str))
        if isinstance(methods_raw, list)
        else ("S256",)
    )
    if "S256" not in methods:
        raise MCPOAuthError("Authorization server does not advertise PKCE S256 support.")
    as_meta = AuthorizationServerMetadata(
        issuer=str(as_data.get("issuer") or auth_origin),
        authorization_endpoint=auth_ep,
        token_endpoint=token_ep,
        registration_endpoint=reg_ep,
        code_challenge_methods_supported=methods,
    )
    return prm, as_meta


def register_dynamic_client(
    registration_endpoint: str,
    redirect_uri: str,
    *,
    client_name: str = "Hachi",
    poster: HttpJsonPoster | None = None,
    allow_private: bool = False,
) -> tuple[str, str | None]:
    """Register an OAuth 2.1 public client via RFC 7591 dynamic client registration."""
    endpoint = _validate_remote_url(registration_endpoint, allow_private=allow_private)
    post = poster or _default_post_json
    status, body = post(
        endpoint,
        {
            "client_name": client_name,
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    if status not in {200, 201}:
        raise MCPOAuthError(
            f"Dynamic client registration failed with HTTP {status}.",
            http_status=502,
        )
    data = _decode_json_object(body, "dynamic client registration response")
    client_id = str(data.get("client_id") or "").strip()
    if not client_id:
        raise MCPOAuthError("Dynamic client registration did not return a client_id.")
    raw_secret = data.get("client_secret")
    client_secret = str(raw_secret) if isinstance(raw_secret, str) and raw_secret else None
    return client_id, client_secret


def build_authorization_url(request: OAuthAuthorizationRequest) -> str:
    """Build an OAuth 2.1 authorization URL with mandatory PKCE S256 parameters."""
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": request.client_id,
        "redirect_uri": request.redirect_uri,
        "code_challenge": request.pkce.code_challenge,
        "code_challenge_method": request.pkce.method,
        "state": request.state,
    }
    if request.scope.strip():
        params["scope"] = request.scope.strip()
    if request.resource.strip():
        params["resource"] = request.resource.strip()
    sep = "&" if "?" in request.authorization_endpoint else "?"
    return f"{request.authorization_endpoint}{sep}{urlencode(params)}"


def exchange_authorization_code(
    request: OAuthCodeExchangeRequest,
    *,
    poster: HttpFormPoster | None = None,
    allow_private: bool = False,
    now: float | None = None,
) -> MCPOAuthToken:
    """Exchange an authorization code and PKCE verifier at the OAuth 2.1 token endpoint."""
    endpoint = _validate_remote_url(request.token_endpoint, allow_private=allow_private)
    form: dict[str, str] = {
        "grant_type": "authorization_code",
        "client_id": request.client_id,
        "code": request.code,
        "redirect_uri": request.redirect_uri,
        "code_verifier": request.code_verifier,
    }
    if request.client_secret:
        form["client_secret"] = request.client_secret
    if request.resource.strip():
        form["resource"] = request.resource.strip()
    post = poster or _default_post_form
    status, body = post(endpoint, form)
    if status != 200:
        raise MCPOAuthError(f"OAuth token exchange failed with HTTP {status}.", http_status=401)
    return _parse_token_response(
        body, token_endpoint=endpoint, client_id=request.client_id, now=now
    )


def refresh_access_token(
    token: MCPOAuthToken,
    *,
    poster: HttpFormPoster | None = None,
    allow_private: bool = False,
    now: float | None = None,
) -> MCPOAuthToken:
    """Refresh an expired OAuth 2.1 access token using its stored refresh token."""
    if not token.refresh_token or not token.token_endpoint or not token.client_id:
        raise MCPOAuthError(
            "Token cannot be refreshed without refresh_token, endpoint, and client_id."
        )
    endpoint = _validate_remote_url(token.token_endpoint, allow_private=allow_private)
    post = poster or _default_post_form
    status, body = post(
        endpoint,
        {
            "grant_type": "refresh_token",
            "refresh_token": token.refresh_token,
            "client_id": token.client_id,
        },
    )
    if status != 200:
        raise MCPOAuthError(f"OAuth token refresh failed with HTTP {status}.", http_status=401)
    refreshed = _parse_token_response(
        body, token_endpoint=endpoint, client_id=token.client_id, now=now
    )
    if not refreshed.refresh_token:
        return MCPOAuthToken(
            access_token=refreshed.access_token,
            token_type=refreshed.token_type,
            refresh_token=token.refresh_token,
            expires_at=refreshed.expires_at,
            scope=refreshed.scope or token.scope,
            token_endpoint=endpoint,
            client_id=token.client_id,
        )
    return refreshed


class MCPOAuthTokenStore:
    """Securely stores and refreshes MCP OAuth 2.1 tokens in Hachi's SecretStore."""

    def __init__(self, secret_store: SecretStore | None = None) -> None:
        self._secret_store = secret_store

    def _store(self) -> SecretStore:
        if self._secret_store is None:
            self._secret_store = create_default_secret_store()
        return self._secret_store

    def _key(self, server_name: str) -> str:
        return f"{_OAUTH_KEY_PREFIX}{server_name}"

    def save(self, server_name: str, token: MCPOAuthToken) -> None:
        """Persist an OAuth token for ``server_name``."""
        self._store().set(
            self._key(server_name),
            json.dumps(token.to_record(), sort_keys=True),
            metadata={"name": self._key(server_name), "labels": {"source": "mcp_oauth"}},
        )

    def load(self, server_name: str) -> MCPOAuthToken | None:
        """Load the stored OAuth token for ``server_name``, or None if absent."""
        raw = self._store().get(self._key(server_name))
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        return MCPOAuthToken.from_record(data)

    def delete(self, server_name: str) -> None:
        """Delete the stored OAuth token for ``server_name``."""
        self._store().delete(self._key(server_name))

    def get_valid_access_token(
        self,
        server_name: str,
        *,
        poster: HttpFormPoster | None = None,
        now: float | None = None,
        allow_private: bool = False,
    ) -> str | None:
        """Return a valid access token, refreshing automatically when expired."""
        token = self.load(server_name)
        if token is None:
            return None
        if not token.is_expired(now=now):
            return token.access_token
        if not token.refresh_token:
            return None
        refreshed = refresh_access_token(token, poster=poster, allow_private=allow_private, now=now)
        self.save(server_name, refreshed)
        return refreshed.access_token


def resolve_oauth_headers(
    server_name: str,
    existing_headers: dict[str, str],
    *,
    token_store: MCPOAuthTokenStore | None = None,
) -> dict[str, str]:
    """Inject ``Authorization: Bearer`` from stored OAuth tokens when not already set."""
    if any(k.lower() == "authorization" for k in existing_headers):
        return dict(existing_headers)
    store = token_store or MCPOAuthTokenStore()
    try:
        access_token = store.get_valid_access_token(server_name)
    except MCPOAuthError:
        return dict(existing_headers)
    if not access_token:
        return dict(existing_headers)
    merged = dict(existing_headers)
    merged["Authorization"] = f"Bearer {access_token}"
    return merged


def _decode_json_object(body: str, label: str) -> dict[str, Any]:
    try:
        decoded = json.loads(body)
    except ValueError as exc:
        raise MCPOAuthError(f"Invalid JSON in {label}: {exc}", http_status=502) from exc
    if not isinstance(decoded, dict):
        raise MCPOAuthError(f"Expected JSON object in {label}.", http_status=502)
    return decoded


def _parse_token_response(
    body: str,
    *,
    token_endpoint: str,
    client_id: str,
    now: float | None,
) -> MCPOAuthToken:
    data = _decode_json_object(body, "OAuth token response")
    access_token = str(data.get("access_token") or "").strip()
    if not access_token:
        raise MCPOAuthError("OAuth token response is missing access_token.")
    expires_in = data.get("expires_in")
    current = time.time() if now is None else now
    expires_at = (
        current + float(expires_in)
        if isinstance(expires_in, (int, float)) and expires_in > 0
        else None
    )
    raw_refresh = data.get("refresh_token")
    return MCPOAuthToken(
        access_token=access_token,
        token_type=str(data.get("token_type") or "Bearer"),
        refresh_token=str(raw_refresh) if isinstance(raw_refresh, str) and raw_refresh else None,
        expires_at=expires_at,
        scope=str(data.get("scope") or ""),
        token_endpoint=token_endpoint,
        client_id=client_id,
    )
