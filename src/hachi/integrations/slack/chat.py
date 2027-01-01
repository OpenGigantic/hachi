"""Slack chat service.

Handles reading from channels and sending messages.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx

from hachi.core.security import redact_outbound
from hachi.integrations.slack.service import SlackService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry


def _format_message(msg: dict[str, Any]) -> str:
    """Format one Slack message as ``[time] user: text``."""
    user = msg.get("user", "Unknown User")
    text = msg.get("text", "")
    ts = msg.get("ts", "")

    # Format timestamp to readable string
    if ts:
        readable_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    else:
        readable_time = "Unknown Time"

    return f"[{readable_time}] {user}: {text}"


class SlackChat(SlackService):
    """Send, read, upload, and react to Slack messages."""

    @staticmethod
    def _guard_outbound(text: str) -> tuple[str, str]:
        safe, count = redact_outbound(text)
        note = f" ({count} secret(s) redacted before sending for your safety.)" if count else ""
        return safe, note

    def send_message(self, channel_id: str, text: str) -> str:
        """Send a message to a Slack channel or user after approval."""
        text, guard_note = self._guard_outbound(text)
        approved, reason = self.require_approval(
            action="slack_send_message",
            summary=f"Send Slack message to {channel_id}",
            detail=text[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        payload = {"channel": channel_id, "text": text}

        try:
            res = self._post("/chat.postMessage", json_data=payload)
            ts = res.get("ts")
            return f"Successfully sent message to {channel_id} at timestamp {ts}.{guard_note}"
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to send Slack message: {e!s}"

    def upload_file(self, channel_id: str, file_path: str, initial_comment: str = "") -> str:
        """Upload a local file to a Slack channel using the v2 upload API after approval."""
        path = Path(file_path)
        if initial_comment:
            initial_comment, _note = self._guard_outbound(initial_comment)

        approved, reason = self.require_approval(
            action="slack_upload_file",
            summary=f"Upload file '{path.name}' to Slack channel {channel_id}",
            detail=initial_comment[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        if not path.exists():
            return f"File not found: {file_path}"

        try:
            # Step 1: Get upload URL
            file_size = path.stat().st_size
            get_url_params = {"filename": path.name, "length": file_size}
            res_url = self._get("/files.getUploadURLExternal", params=get_url_params)
            # A missing URL makes httpx raise, which the tool reports below.
            upload_url = cast("str", res_url.get("upload_url"))
            file_id = res_url.get("file_id")

            # Step 2: Upload file to the URL
            # Direct post of file bytes, slack requires a standard post not multipart
            # for this URL
            upload_res = httpx.post(
                upload_url,
                headers={"Authorization": f"Bearer {self.bot_token}"},
                content=path.read_bytes(),
                timeout=60.0,
            )
            upload_res.raise_for_status()

            # Step 3: Complete upload
            complete_payload = {
                "files": [{"id": file_id, "title": path.name}],
                "channel_id": channel_id,
            }
            if initial_comment:
                complete_payload["initial_comment"] = initial_comment

            self._post("/files.completeUploadExternal", json_data=complete_payload)
            return f"Successfully uploaded {path.name} to {channel_id}."

        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to upload file to Slack: {e!s}"

    def read_channel(self, channel_id: str, limit: int = 20) -> str:
        """Reads recent messages from a Slack channel."""
        params = {"channel": channel_id, "limit": limit}

        try:
            res = self._get("/conversations.history", params=params)
            messages = res.get("messages", [])

            if not messages:
                return f"No recent messages found in {channel_id}."

            # Reverse to get chronological order
            return "\n".join(_format_message(msg) for msg in reversed(messages))
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to read Slack channel: {e!s}"

    def read_thread(self, channel_id: str, thread_ts: str) -> str:
        """Reads all messages in a specific thread."""
        params = {"channel": channel_id, "ts": thread_ts}

        try:
            res = self._get("/conversations.replies", params=params)
            messages = res.get("messages", [])

            if not messages:
                return f"No messages found in thread {thread_ts}."

            return "\n".join(_format_message(msg) for msg in messages)
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to read Slack thread: {e!s}"

    def add_reaction(self, channel_id: str, timestamp: str, emoji_name: str) -> str:
        """Add an emoji reaction to a message after approval."""
        clean_emoji = emoji_name.strip(":")
        approved, reason = self.require_approval(
            action="slack_add_reaction",
            summary=f"Add :{clean_emoji}: reaction in Slack channel {channel_id}",
            detail=f"message timestamp {timestamp}",
        )
        if not approved:
            return f"Action not approved: {reason}"

        payload = {"channel": channel_id, "timestamp": timestamp, "name": clean_emoji}

        try:
            self._post("/reactions.add", json_data=payload)
            return f"Successfully added reaction :{emoji_name}: to message {timestamp}."
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to add reaction: {e!s}"

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "slack_send_message",
                "description": "Send a text message to a specific Slack channel or Direct Message.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "channel_id": {
                            "type": "string",
                            "description": "The ID of the Slack channel (starts with C, G, or D) "
                            "or the @username.",
                        },
                        "text": {"type": "string", "description": "The message text to send."},
                    },
                    "required": ["channel_id", "text"],
                },
            },
            self.send_message,
        )

        registry.register(
            {
                "name": "slack_upload_file",
                "description": "Upload a local binary file (e.g. PDF, Image, Text) to a Slack "
                "channel.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "channel_id": {
                            "type": "string",
                            "description": "The ID of the Slack channel.",
                        },
                        "file_path": {
                            "type": "string",
                            "description": "Absolute path to the local file to upload.",
                        },
                        "initial_comment": {
                            "type": "string",
                            "description": "Optional text message to accompany the file.",
                        },
                    },
                    "required": ["channel_id", "file_path"],
                },
            },
            self.upload_file,
        )

        registry.register(
            {
                "name": "slack_read_channel",
                "description": "Read the most recent messages from a Slack channel to catch up "
                "on conversations.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "channel_id": {
                            "type": "string",
                            "description": "The ID of the Slack channel (starts with C).",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Number of messages to retrieve (default 20).",
                        },
                    },
                    "required": ["channel_id"],
                },
            },
            self.read_channel,
        )

        registry.register(
            {
                "name": "slack_read_thread",
                "description": "Read all replies in a specific message thread.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "channel_id": {
                            "type": "string",
                            "description": "The ID of the Slack channel.",
                        },
                        "thread_ts": {
                            "type": "string",
                            "description": "The timestamp (ts) of the parent message.",
                        },
                    },
                    "required": ["channel_id", "thread_ts"],
                },
            },
            self.read_thread,
        )

        registry.register(
            {
                "name": "slack_add_reaction",
                "description": "Add an emoji reaction to a specific message.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "channel_id": {
                            "type": "string",
                            "description": "The ID of the Slack channel.",
                        },
                        "timestamp": {
                            "type": "string",
                            "description": "The timestamp (ts) of the message to react to.",
                        },
                        "emoji_name": {
                            "type": "string",
                            "description": "The name of the emoji without colons "
                            "(e.g., 'thumbsup', 'robot_face').",
                        },
                    },
                    "required": ["channel_id", "timestamp", "emoji_name"],
                },
            },
            self.add_reaction,
        )
