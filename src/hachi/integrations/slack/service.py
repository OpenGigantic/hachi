"""Base Slack service.

Provides the core HTTP client wrapper and authentication headers for the Slack Web API.

Token model
-----------
*Bot token* (``slack_bot_token``, prefix ``xoxb-``): used for channel and chat operations.
*User token* (``slack_user_token``, prefix ``xoxp-``): required for user-scoped APIs such
as ``search.messages``.  Both are loaded lazily so that a missing credential does not abort
TUI boot; each call site calls the appropriate ``_ensure_*`` helper before making the request.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

import httpx

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry
    from hachi.core.security import ActionApprover


class SlackAPIError(HachiError):
    """Slack answered a Web API call with ``ok: false``."""


def _checked(response: httpx.Response) -> dict[str, Any]:
    """Return the response body, or raise SlackAPIError when Slack reports a failure."""
    data: dict[str, Any] = response.json()
    if not data.get("ok"):
        error_msg = data.get("error", "Unknown Slack API error")
        needed = data.get("needed")
        provided = data.get("provided")
        detail = f" (needed={needed}, provided={provided})" if needed or provided else ""
        raise SlackAPIError(f"Slack API returned error: {error_msg}{detail}")
    return data


class SlackService:
    """Base service for Slack API integrations.

    Handles authentication and provides a pre-configured HTTP client.

    Attributes:
        bot_token: The ``xoxb-`` bot token, used for most channel/chat endpoints.
        user_token: The ``xoxp-`` user OAuth token, required for user-scoped endpoints such as
            ``search.messages``.  May be ``None`` if the user has not configured it.
    """

    BASE_URL = "https://slack.com/api"

    def __init__(self, approver: ActionApprover | None = None) -> None:
        """Read the Slack tokens from the vault without prompting."""
        from hachi.core.security import CredentialVault

        self._approver = approver
        self._vault = CredentialVault()
        # Avoid interactive stdin prompts during TUI boot. We resolve lazily per call.
        # get_token raises ValueError when the key is absent; swallow it so a missing credential
        # does not abort TUI boot or tool-registry mount.
        self.bot_token: str | None
        try:
            self.bot_token = self._vault.get_token("slack_bot_token", prompt_if_missing=False)
        except ValueError:
            self.bot_token = None
        # User token is optional: only needed for user-scoped endpoints (e.g. search.messages).
        self.user_token: str | None
        try:
            self.user_token = self._vault.get_token("slack_user_token", prompt_if_missing=False)
        except ValueError:
            self.user_token = None

    def require_approval(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Gate a write action behind the session approver, failing safe when absent.

        Args:
            action: Canonical tool name (e.g. ``"slack_send_message"``).
            summary: Short human-readable summary of the write operation.
            detail: Optional extended context for the approval prompt.

        Returns:
            ``(True, reason)`` if approved; ``(False, reason)`` if denied.
        """
        if self._approver is not None:
            return self._approver.require(action, summary, detail)
        return (False, "No approver connected for this session; destructive action blocked.")

    def _ensure_token(self) -> None:
        """Ensure the bot token is available; raise with an actionable message if not."""
        if self.bot_token:
            return
        with contextlib.suppress(ValueError):
            self.bot_token = self._vault.get_token("slack_bot_token", prompt_if_missing=False)
        if not self.bot_token:
            raise ValueError("Missing Slack Bot Token. Run: hachi secrets --set slack_bot_token")

    def _ensure_user_token(self) -> None:
        """Ensure the user token (xoxp-) is available; raise with an actionable message if not."""
        if self.user_token:
            return
        with contextlib.suppress(ValueError):
            self.user_token = self._vault.get_token("slack_user_token", prompt_if_missing=False)
        if not self.user_token:
            raise ValueError(
                "This Slack API endpoint requires a user OAuth token (xoxp-). "
                "Run: hachi secrets --set slack_user_token"
            )

    @property
    def headers(self) -> dict[str, str]:
        """Returns the bot-token headers for Slack API requests."""
        self._ensure_token()
        return {
            "Authorization": f"Bearer {self.bot_token}",
            "Content-Type": "application/json; charset=utf-8",
        }

    @property
    def user_headers(self) -> dict[str, str]:
        """Returns the user-token (xoxp-) headers for user-scoped Slack API requests."""
        self._ensure_user_token()
        return {
            "Authorization": f"Bearer {self.user_token}",
            "Content-Type": "application/json; charset=utf-8",
        }

    def _post(self, endpoint: str, json_data: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        response = httpx.post(url, headers=self.headers, json=json_data or {}, timeout=30.0)
        response.raise_for_status()

        return _checked(response)

    def _post_multipart(
        self,
        endpoint: str,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._ensure_token()
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"

        # Don't use standard headers because httpx must set the Content-Type to
        # multipart/form-data with boundary
        multipart_headers = {"Authorization": f"Bearer {self.bot_token}"}

        response = httpx.post(
            url, headers=multipart_headers, data=data or {}, files=files or {}, timeout=60.0
        )
        response.raise_for_status()

        return _checked(response)

    def _get(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        response = httpx.get(url, headers=self.headers, params=params, timeout=30.0)
        response.raise_for_status()

        return _checked(response)

    def _get_as_user(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Make a GET request authenticated with the user token (xoxp-) instead of the bot token.

        Use this for Slack API endpoints that require user-scoped OAuth (e.g. search.messages).
        Raises ValueError (via _ensure_user_token) if no user token has been configured.
        """
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        response = httpx.get(url, headers=self.user_headers, params=params, timeout=30.0)
        response.raise_for_status()

        return _checked(response)

    def register_tools(self, registry: ToolRegistry) -> None:
        """To be implemented by subclasses to register their specific tools."""
