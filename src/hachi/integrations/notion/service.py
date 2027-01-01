"""Base Notion service.

Provides the core HTTP client wrapper and authentication headers for the Notion API.
"""

from __future__ import annotations

import contextlib
import time
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.agent import ToolRegistry
    from hachi.core.security import ActionApprover


# Notion allows about three requests a second, and says how long to wait after a 429.
# The waits are short, because a tool call as a whole has to end within two minutes.
_MAX_RETRIES = 3
_MAX_WAIT_SECONDS = 10.0


def _retry_delay(response: httpx.Response) -> float:
    """Return how many seconds a rate-limited response asks to wait, up to the limit."""
    try:
        wait = float(response.headers.get("Retry-After", "1"))
    except ValueError:
        wait = 1.0
    return min(max(wait, 0.0), _MAX_WAIT_SECONDS)


class NotionService:
    """Base service for Notion API integrations.

    Handles authentication and provides a pre-configured HTTP client.
    """

    BASE_URL = "https://api.notion.com/v1"
    # 2025-09-03 dropped POST /v1/databases/{id}/query; pin to a version that still supports it.
    NOTION_VERSION = "2022-06-28"

    def __init__(self, approver: ActionApprover | None = None) -> None:
        """Read the Notion API key from the vault without prompting."""
        from hachi.core.security import CredentialVault

        self._approver = approver
        self._vault = CredentialVault()
        # Avoid interactive stdin prompts during TUI boot. We resolve lazily per call.
        # get_token raises ValueError when the key is absent; catch so a missing Notion
        # credential doesn't abort the entire tool-registry mount.
        self.api_key: str | None
        try:
            self.api_key = self._vault.get_token("notion_api_key", prompt_if_missing=False)
        except ValueError:
            self.api_key = None

    def require_approval(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Gate a write action behind the session approver, failing safe when absent.

        Args:
            action: Canonical tool name (e.g. ``"notion_create_page"``).
            summary: Short human-readable summary of the write operation.
            detail: Optional extended context for the approval prompt.

        Returns:
            ``(True, reason)`` if approved; ``(False, reason)`` if denied.
        """
        if self._approver is not None:
            return self._approver.require(action, summary, detail)
        return (False, "No approver connected for this session; destructive action blocked.")

    def _ensure_api_key(self) -> None:
        if self.api_key:
            return
        with contextlib.suppress(ValueError):
            self.api_key = self._vault.get_token("notion_api_key", prompt_if_missing=False)
        if not self.api_key:
            raise ValueError("Missing Notion API key. Run: hachi secrets --set notion_api_key")

    @property
    def headers(self) -> dict[str, str]:
        """Returns the required headers for Notion API requests."""
        self._ensure_api_key()
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Notion-Version": self.NOTION_VERSION,
            "Content-Type": "application/json",
        }

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        """Raise with the Notion API error body so the agent gets the actionable reason."""
        if response.is_success:
            return
        detail = ""
        try:
            body = response.json()
            code = body.get("code", "")
            message = body.get("message", "")
            detail = f"{code}: {message}" if code else message
        except (ValueError, AttributeError, RecursionError):
            detail = response.text.strip()
        # prose: off
        raise RuntimeError(
            f"Notion API error {response.status_code}" + (f" — {detail}" if detail else "")
        )
        # prose: on

    def _get(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._send(httpx.get, endpoint, params=params)

    def _post(self, endpoint: str, json_data: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._send(httpx.post, endpoint, json=json_data or {})

    def _patch(self, endpoint: str, json_data: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._send(httpx.patch, endpoint, json=json_data or {})

    def _send(
        self,
        request: Callable[..., httpx.Response],
        endpoint: str,
        **content: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Send a request, and again after a rate limit, which means that nothing was done."""
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        for attempt in range(_MAX_RETRIES + 1):
            response = request(url, headers=self.headers, timeout=30.0, **content)
            if response.status_code != 429 or attempt == _MAX_RETRIES:
                break
            time.sleep(_retry_delay(response))
        self._raise_for_status(response)
        data: dict[str, Any] = response.json()
        return data

    def register_tools(self, registry: ToolRegistry) -> None:
        """To be implemented by subclasses to register their specific tools."""
