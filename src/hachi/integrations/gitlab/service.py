"""GitLab API client shared by native GitLab services."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

import httpx

from hachi.core.config import read_env

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry
    from hachi.core.security import ActionApprover

_UNSAFE_SEGMENT_CHARS = frozenset({"?", "#", "%"})
_MAX_DETAIL_CHARS = 300


def _load_vault_personal_token() -> str | None:
    """Return a stored GitLab personal access token from the vault, if any."""
    from hachi.core.security import CredentialVault

    try:
        token = CredentialVault().get_token("gitlab_personal_token", prompt_if_missing=False)
    except ValueError:
        return None
    return token if isinstance(token, str) and token else None


def normalize_gitlab_base_url(raw: str) -> str:
    """Validate and normalize a GitLab instance or API v4 base URL.

    Accepts either an instance origin (``https://gitlab.example.com``) or an explicit
    v4 API root (``https://gitlab.example.com/api/v4``). Rejects non-HTTP schemes,
    embedded credentials, queries, and fragments.
    """
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        raise ValueError("GitLab base URL must not be empty.")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("GitLab base URL must start with http:// or https:// and include a host.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("GitLab base URL must not include credentials, query, or fragment.")
    if parsed.path.rstrip("/").endswith("/api/v4"):
        return cleaned
    return f"{cleaned}/api/v4"


def _format_error_message(response: httpx.Response) -> str:
    """Build an actionable error message from a failed GitLab API response."""
    detail = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            raw_msg = payload.get("message") or payload.get("error") or ""
            detail = str(raw_msg) if raw_msg else ""
    except (ValueError, AttributeError, RecursionError):
        detail = response.text[:_MAX_DETAIL_CHARS]

    message = f"GitLab API error {response.status_code}"
    if detail:
        message += f": {detail}"
    if response.status_code == 401:
        message += ". Reconnect GitLab in Integrations or update your personal access token."
    elif response.status_code == 403:
        message += ". Check the token scopes (read_api or api) and project access."
    elif response.status_code == 404:
        message += ". The project or resource may be private or unavailable to this account."
    elif response.status_code == 422:
        message += ". Verify the branch names, issue fields, or merge request parameters."
    return message


class GitLabService:
    """Authenticated GitLab API base service supporting SaaS and self-hosted instances."""

    BASE_URL = "https://gitlab.com/api/v4"

    def __init__(
        self,
        approver: ActionApprover | None = None,
        base_url: str | None = None,
    ) -> None:
        self._approver = approver
        self._token: str | None = None
        self._explicit_base_url = normalize_gitlab_base_url(base_url) if base_url else None

    @property
    def api_base_url(self) -> str:
        """Resolve the active GitLab API v4 base URL."""
        if self._explicit_base_url is not None:
            return self._explicit_base_url
        configured = read_env("HACHI_GITLAB_BASE_URL")
        if configured:
            return normalize_gitlab_base_url(configured)
        return self.BASE_URL

    def _access_token(self) -> str:
        if self._token:
            return self._token

        from hachi.integrations.oauth_flow import OAuthTokenStore, refresh_oauth_token

        store = OAuthTokenStore()
        token_data = store.load("gitlab")
        access_token = token_data.get("access_token") if token_data else None
        if isinstance(access_token, str) and access_token:
            expires_at = token_data.get("expires_at") if token_data else None
            if isinstance(expires_at, (int, float)) and expires_at <= time.time() + 60:
                try:
                    token_data = refresh_oauth_token("gitlab", token_data or {})
                except (RuntimeError, ValueError) as exc:
                    raise RuntimeError(
                        "GitLab access token expired and refresh failed. "
                        "Reconnect GitLab in Integrations."
                    ) from exc
                store.save("gitlab", token_data)
                access_token = token_data.get("access_token")
                if not isinstance(access_token, str) or not access_token:
                    raise RuntimeError("GitLab refresh returned no access token.")
            return access_token

        vault_token = _load_vault_personal_token()
        if vault_token:
            return vault_token

        for env_name in ("GITLAB_TOKEN", "GITLAB_PRIVATE_TOKEN"):
            env_token = read_env(env_name)
            if env_token:
                return env_token

        raise ValueError(
            "GitLab is not connected. Open Integrations to connect GitLab, or store a "
            "personal access token via `hachi secrets --set gitlab_personal_token`."
        )

    @property
    def headers(self) -> dict[str, str]:
        """Build authenticated GitLab API request headers."""
        return {
            "Authorization": f"Bearer {self._access_token()}",
            "Accept": "application/json",
        }

    def require_approval(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Gate a write action behind the session approver, failing safe when absent.

        Args:
            action: Canonical tool name (e.g. ``"gitlab_create_issue"``).
            summary: Short human-readable summary of the write operation.
            detail: Optional extended details for the approval prompt.

        Returns:
            ``(True, reason)`` if approved; ``(False, reason)`` if denied.
        """
        if self._approver is not None:
            return self._approver.require(action, summary, detail)
        return (False, "No approver connected for this session; destructive action blocked.")

    @staticmethod
    def project_id(project: str | int) -> str:
        """Return a safe GitLab project identifier; paths are encoded as one URL segment."""
        value = str(project).strip()
        if (
            not value
            or value in {".", ".."}
            or any(ord(char) < 33 for char in value)
            or any(char in value for char in {"?", "#", "%", "\\\\"})
        ):
            raise ValueError("project must be a numeric ID or full project path.")
        if value.isdigit():
            return value
        return quote(value, safe="")

    @staticmethod
    def validate_ref(ref: str, *, label: str = "ref") -> str:
        """Validate a Git branch or ref name without control or URL query characters."""
        if (
            not ref
            or ref.startswith("/")
            or ref.endswith("/")
            or ".." in ref
            or "\\" in ref
            or any(ord(char) < 33 for char in ref)
            or any(char in _UNSAFE_SEGMENT_CHARS for char in ref)
        ):
            raise ValueError(f"Invalid GitLab {label} name.")
        return ref

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Send an authenticated HTTP request to GitLab and parse the JSON body."""
        url = f"{self.api_base_url}/{endpoint.lstrip('/')}"
        try:
            response = httpx.request(
                method,
                url,
                headers=self.headers,
                params=params,
                json=json_data,
                timeout=30.0,
                follow_redirects=False,
            )
        except httpx.RequestError as exc:
            raise RuntimeError("Network error contacting the GitLab API.") from exc

        if not response.is_success:
            raise RuntimeError(_format_error_message(response))

        if response.status_code == 204 or not response.content:
            return {}

        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError("GitLab API returned a non-JSON response.") from exc
        if not isinstance(payload, (dict, list)):
            raise RuntimeError("GitLab API returned an unexpected response.")
        return payload

    def _get(
        self, endpoint: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | list[Any]:
        """Send an authenticated GET request and return the JSON payload."""
        return self._request("GET", endpoint, params=params)

    def _post(self, endpoint: str, json_data: dict[str, Any]) -> dict[str, Any]:
        """Send an authenticated POST request and return the JSON object."""
        return self._require_object(self._request("POST", endpoint, json_data=json_data))

    def _put(self, endpoint: str, json_data: dict[str, Any]) -> dict[str, Any]:
        """Send an authenticated PUT request and return the JSON object."""
        return self._require_object(self._request("PUT", endpoint, json_data=json_data))

    @staticmethod
    def _require_object(payload: dict[str, Any] | list[Any]) -> dict[str, Any]:
        """Ensure an API payload is a JSON object."""
        if not isinstance(payload, dict):
            raise RuntimeError("GitLab API returned an unexpected list.")
        return payload

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register this service's tools in *registry*."""
        raise NotImplementedError
