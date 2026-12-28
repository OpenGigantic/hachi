"""Discord channel adapter: sends replies through the Discord sender.

The sender lives in :mod:`hachi.integrations.messaging.discord`, where the
agent's messaging tools use it too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.channels.base import ChannelAdapter, InboundMessage, OutboundMessage
from hachi.integrations.messaging.chat_text import DISCORD, split_with_symbols
from hachi.integrations.messaging.discord import MAX_CONTENT

if TYPE_CHECKING:
    from hachi.integrations.messaging.discord import DiscordSender


class DiscordAdapter(ChannelAdapter):
    """Send-only Discord transport (inbound arrives via gateway webhook, not polling)."""

    name = "discord"

    def __init__(self, sender: DiscordSender) -> None:
        self._sender = sender

    def send(self, message: OutboundMessage) -> None:
        """Send an answer to ``message.recipient_id``, as several messages if it is long."""
        for part in split_with_symbols(message.text, MAX_CONTENT, DISCORD):
            self._sender.send(content=part, channel=message.recipient_id)

    def poll_once(self) -> list[InboundMessage]:
        return []  # Discord inbound is delivered to /channels/discord/inbound, not polled.
