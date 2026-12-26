"""Slack channel adapter: sends replies through the Slack sender.

The sender lives in :mod:`hachi.integrations.messaging.slack`, where the
agent's messaging tools use it too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.channels.base import ChannelAdapter, InboundMessage, OutboundMessage
from hachi.integrations.messaging.chat_text import SLACK, split_with_symbols

if TYPE_CHECKING:
    from hachi.integrations.messaging.slack import SlackSender


# Slack asks for at most this many characters in one message, and cuts at 40,000.
_MAX_TEXT = 4000


class SlackAdapter(ChannelAdapter):
    """Send-only Slack transport (inbound arrives via the Events API webhook, not polling)."""

    name = "slack"

    def __init__(self, sender: SlackSender) -> None:
        self._sender = sender

    def send(self, message: OutboundMessage) -> None:
        """Send an answer to ``message.recipient_id``, as several messages if it is long."""
        for part in split_with_symbols(message.text, _MAX_TEXT, SLACK):
            self._sender.send(text=part, channel=message.recipient_id)

    def poll_once(self) -> list[InboundMessage]:
        return []  # Slack inbound is delivered to /channels/slack/inbound, not polled.
