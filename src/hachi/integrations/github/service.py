"""Authenticated GitHub API client shared by native GitHub services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from hachi.core.config import read_env
from hachi.integrations.github._gh_cli import gh_cli_token

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry
    from hachi.core.security import ActionApprover

_UNSAFE_SEGMENT_CHARS = frozenset({"?", "#", "%"})
_MAX_DETAIL_CHARS = 300


def _load_vault_personal_token() -> str | None:
    """Return a stored fine-grained GitHub personal token from the vault, if any."""
    from hachi.core.security import CredentialVault

    try:
        token = CredentialVault().get_token("github_personal_token", prompt_if_missing=False)
    except ValueError:
        return None
    return token if isinstance(token, str) and token else None


def _format_error_message(response: httpx.Response) -> str:
    """Build an actionable error message from a failed GitHub API response."""
    detail = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            detail = str(payload.get("message", ""))
    except (ValueError, AttributeError, RecursionError):
        detail = response.text[:_MAX_DETAIL_CHARS]

    message = f"GitHub API error {response.status_code}"
    if detail:
        message = f"{message}: {detail}"
    if response.status_code == 401:
        message += ". Reconnect GitHub in Integrations or update your personal access token."
    elif response.status_code == 403:
        message += ". Check GitHub API rate limits and the permissions granted to Hachi."
    elif response.status_code == 404:
        message += (
            ". Check the repository name and confirm your token has access to private "
            "repositories if it is private."
        )
    elif response.status_code == 422:
        message += ". Verify the branch, ref, file SHA, or pull request parameters."
    return message


class GitHubService:
    """Base class for GitHub API services.

    Tokens are resolved on demand on every call so disconnecting, reconnecting,
    or rotating credentials takes effect without restarting Hachi.
    """

    BASE_URL = "https://api.github.com"
    API_VERSION = "2022-11-28"

    def __init__(self, approver: ActionApprover | None = None) -> None:
        self._approver = approver

    def _access_token(self) -> str:
        """Resolve a GitHub token from the gh CLI, OAuth storage, vault PAT, or environment."""
        from hachi.integrations.oauth_flow import OAuthTokenStore

        gh_token = gh_cli_token()
        if gh_token:
            return gh_token

        token_data = OAuthTokenStore().load("github")
        access_token = token_data.get("access_token") if token_data else None
        if isinstance(access_token, str) and access_token:
            return access_token

        vault_token = _load_vault_personal_token()
        if vault_token:
            return vault_token

        for env_name in ("GITHUB_TOKEN", "GH_TOKEN"):
            env_token = read_env(env_name)
            if env_token:
                return env_token

        raise ValueError(
            "GitHub is not connected. Run `gh auth login` on this machine, connect "
            "GitHub in Integrations, or store a fine-grained personal access token via "
            "`hachi secrets --set github_personal_token`."
        )

    @property
    def headers(self) -> dict[str, str]:
        """Build authenticated GitHub REST API request headers."""
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._access_token()}",
            "X-GitHub-Api-Version": self.API_VERSION,
        }

    def require_approval(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Gate a write action behind the session approver, failing safe when absent.

        Args:
            action: Canonical action name (e.g. ``"github_create_issue"``).
            summary: Short human-readable summary of the write operation.
            detail: Optional extended details for the approval prompt.

        Returns:
            ``(True, reason)`` if approved; ``(False, reason)`` if denied.
        """
        if self._approver is not None:
            return self._approver.require(action, summary, detail)
        return (False, "No approver connected for this session; destructive action blocked.")

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
    ) -> dict[str, Any] | list[Any]:
        """Send an authenticated HTTP request to GitHub and parse the JSON body."""
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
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
            raise RuntimeError("Network error contacting the GitHub API.") from exc

        if not response.is_success:
            raise RuntimeError(_format_error_message(response))

        if response.status_code == 204 or not response.content:
            return {}

        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError("GitHub API returned a non-JSON response.") from exc
        if not isinstance(payload, (dict, list)):
            raise RuntimeError("GitHub API returned an unexpected response.")
        return payload

    def _get(
        self, endpoint: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | list[Any]:
        """Send an authenticated GET request and return the JSON document."""
        return self._request("GET", endpoint, params=params)

    def _post(self, endpoint: str, json_data: dict[str, Any]) -> dict[str, Any]:
        """Send an authenticated POST request and return the JSON object."""
        return self._require_object(self._request("POST", endpoint, json_data=json_data))

    def _patch(self, endpoint: str, json_data: dict[str, Any]) -> dict[str, Any]:
        """Send an authenticated PATCH request and return the JSON object."""
        return self._require_object(self._request("PATCH", endpoint, json_data=json_data))

    def _put(self, endpoint: str, json_data: dict[str, Any]) -> dict[str, Any]:
        """Send an authenticated PUT request and return the JSON object."""
        return self._require_object(self._request("PUT", endpoint, json_data=json_data))

    def _delete(self, endpoint: str) -> dict[str, Any]:
        """Send an authenticated DELETE request and return the JSON object (or empty dict)."""
        return self._require_object(self._request("DELETE", endpoint))

    @staticmethod
    def _require_object(payload: dict[str, Any] | list[Any]) -> dict[str, Any]:
        """Ensure an API payload is a JSON object."""
        if not isinstance(payload, dict):
            raise RuntimeError("GitHub API returned an unexpected list.")
        return payload

    @staticmethod
    def repository_slug(owner: str, repo: str) -> str:
        """Validate owner and repository names before interpolating into a URL."""
        for name, value in (("owner", owner), ("repository", repo)):
            if (
                not value
                or value in {".", ".."}
                or "/" in value
                or "\\" in value
                or any(ord(char) < 33 for char in value)
                or any(char in _UNSAFE_SEGMENT_CHARS for char in value)
            ):
                raise ValueError(f"Invalid GitHub {name} name.")
        return f"{owner}/{repo}"

    @staticmethod
    def validate_relative_path(path: str, *, allow_empty: bool = False) -> str:
        """Validate a repository-relative path without traversal or control characters."""
        if not path:
            if allow_empty:
                return ""
            raise ValueError("path must be a relative repository path without control characters.")
        if path.startswith("/") or "\\" in path or any(ord(char) < 32 for char in path):
            raise ValueError("path must be a relative repository path without control characters.")
        if any(part in {".", ".."} for part in path.split("/")):
            raise ValueError("path cannot contain dot or parent path segments.")
        return path

    @staticmethod
    def validate_ref(ref: str, *, label: str = "ref") -> str:
        """Validate a Git branch name or ref without control or URL query characters."""
        if (
            not ref
            or ref.startswith("/")
            or ref.endswith("/")
            or ".." in ref
            or "\\" in ref
            or any(ord(char) < 33 for char in ref)
            or any(char in _UNSAFE_SEGMENT_CHARS for char in ref)
        ):
            raise ValueError(f"Invalid GitHub {label} name.")
        return ref

    def register_tools(self, registry: ToolRegistry) -> None:
        """Implemented by a concrete service."""
