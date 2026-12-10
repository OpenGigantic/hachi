"""Base Notion service.

Provides the core HTTP client wrapper and authentication headers for the Notion API.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry


class NotionService:
    """Base service for Notion API integrations.

    Handles authentication and provides a pre-configured HTTP client.
    """

    BASE_URL = "https://api.notion.com/v1"
    # 2025-09-03 dropped POST /v1/databases/{id}/query; pin to a version that still supports it.
    NOTION_VERSION = "2022-06-28"

    def __init__(self) -> None:
        """Read the Notion API key from the vault without prompting."""
        from hachi.core.security import CredentialVault

        self._vault = CredentialVault()
        # Avoid interactive stdin prompts during TUI boot. We resolve lazily per call.
        # get_token raises ValueError when the key is absent; catch so a missing Notion
        # credential doesn't abort the entire tool-registry mount.
        self.api_key: str | None
        try:
            self.api_key = self._vault.get_token("notion_api_key", prompt_if_missing=False)
        except ValueError:
            self.api_key = None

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
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        response = httpx.get(url, headers=self.headers, params=params, timeout=30.0)
        self._raise_for_status(response)
        data: dict[str, Any] = response.json()
        return data

    def _post(self, endpoint: str, json_data: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        response = httpx.post(url, headers=self.headers, json=json_data or {}, timeout=30.0)
        self._raise_for_status(response)
        data: dict[str, Any] = response.json()
        return data

    def _patch(self, endpoint: str, json_data: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        response = httpx.patch(url, headers=self.headers, json=json_data or {}, timeout=30.0)
        self._raise_for_status(response)
        data: dict[str, Any] = response.json()
        return data

    def register_tools(self, registry: ToolRegistry) -> None:
        """To be implemented by subclasses to register their specific tools."""
