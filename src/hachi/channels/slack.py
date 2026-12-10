"""Slack channel adapter: sends replies through the Slack sender.

The sender lives in :mod:`hachi.integrations.messaging.slack`, where the
agent's messaging tools use it too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.channels.base import ChannelAdapter, InboundMessage, OutboundMessage

if TYPE_CHECKING:
    from hachi.integrations.messaging.slack import SlackSender


class SlackAdapter(ChannelAdapter):
    """Send-only Slack transport (inbound arrives via the Events API webhook, not polling)."""

    name = "slack"

    def __init__(self, sender: SlackSender) -> None:
        self._sender = sender

    def send(self, message: OutboundMessage) -> None:
        self._sender.send(text=message.text, channel=message.recipient_id)

    def poll_once(self) -> list[InboundMessage]:
        return []  # Slack inbound is delivered to /channels/slack/inbound, not polled.
