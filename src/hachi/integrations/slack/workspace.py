"""Slack workspace service.

Handles searching, listing channels, and other workspace-level operations.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from hachi.integrations.slack.service import SlackService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

# Slack recommends at most 200 channels per page, and allows about 20 such calls a minute.
_CHANNEL_PAGE_SIZE = 200
_CHANNEL_PAGE_LIMIT = 20
_DEFAULT_CHANNELS = 50


class SlackWorkspace(SlackService):
    """Search messages and list channels across a Slack workspace."""

    def search_messages(self, query: str, limit: int = 10) -> str:
        """Searches for messages across the entire Slack workspace.

        Requires a user OAuth token (``xoxp-``) with the ``search:read`` scope. Bot tokens
        (``xoxb-``) cannot call ``search.messages``.  Configure the user token via:
        ``hachi secrets --set slack_user_token``
        """
        params = {"query": query, "count": limit}

        try:
            res = self._get_as_user("/search.messages", params=params)
            messages = res.get("messages", {}).get("matches", [])

            if not messages:
                return f"No messages found matching '{query}'."

            formatted = []
            for msg in messages:
                channel = msg.get("channel", {}).get("name", "Unknown Channel")
                user = msg.get("username", "Unknown User")
                text = msg.get("text", "")
                ts = msg.get("ts", "")

                if ts:
                    readable_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
                else:
                    readable_time = "Unknown Time"

                formatted.append(f"[{readable_time}] [#{channel}] {user}: {text}")

            return "\n\n".join(formatted)
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to search Slack workspace: {e!s}"

    def list_channels(self, limit: int = _DEFAULT_CHANNELS) -> str:
        """Lists available public and private channels the bot has access to."""
        try:
            channels, note = self._read_channels(limit if limit > 0 else _DEFAULT_CHANNELS)
            if not channels:
                return note or "No channels found or bot doesn't have access to any channels."

            formatted = []
            for c in channels:
                name = c.get("name", "Unknown")
                c_id = c.get("id", "Unknown")
                is_private = c.get("is_private", False)
                type_str = "Private" if is_private else "Public"

                formatted.append(f"[{type_str}] #{name} (ID: {c_id})")

            if note:
                formatted.append(note)
            return "\n".join(formatted)
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to list Slack channels: {e!s}"

    def _read_channels(self, limit: int) -> tuple[list[dict[str, Any]], str]:
        """Return up to ``limit`` channels, and a note when the list may be incomplete.

        Slack leaves archived channels out only after it has cut the page, so a page can
        hold few channels, or none, while more follow.
        """
        channels: list[dict[str, Any]] = []
        params: dict[str, Any] = {
            "types": "public_channel,private_channel",
            "exclude_archived": "true",
            "limit": _CHANNEL_PAGE_SIZE,
        }
        for _ in range(_CHANNEL_PAGE_LIMIT):
            try:
                page = self._get("/conversations.list", params=params)
            except Exception as exc:
                if not channels:
                    raise
                return channels, f"[The list stops here because Slack failed: {exc!s}]"
            channels += page.get("channels", [])
            cursor = (page.get("response_metadata") or {}).get("next_cursor", "")
            if len(channels) > limit or (cursor and len(channels) == limit):
                return channels[:limit], "[More channels may exist. Raise limit to see them.]"
            if not cursor:
                return channels, ""
            params["cursor"] = cursor
        return channels, f"[Stopped after {_CHANNEL_PAGE_LIMIT} pages. More channels may exist.]"

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "slack_list_channels",
                "description": "List all public and private channels the bot has access to. "
                "Use this to find the correct channel_id.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "description": "Max number of channels to list (default 50).",
                        }
                    },
                },
            },
            self.list_channels,
        )

        registry.register(
            {
                "name": "slack_search_messages",
                "description": "Search for specific messages across the entire Slack workspace. "
                "Note: This may require user token scopes depending on workspace settings.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "The search query/keywords."},
                        "limit": {
                            "type": "integer",
                            "description": "Max number of results (default 10).",
                        },
                    },
                    "required": ["query"],
                },
            },
            self.search_messages,
        )
