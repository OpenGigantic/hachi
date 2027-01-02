"""Multi-channel chat adapters.

Lets users talk to Hachi from where they already are (Telegram today, with
Slack / Discord / WhatsApp following the same contract) instead of only the TUI
or web app. Inbound messages are routed (with per-sender session continuity and
an optional allowlist) into agent sessions, and replies are sent back out.

The routing core (:class:`ChannelRouter`) is transport-agnostic and pure, so it
is fully unit-testable without any network or bot credentials.
"""

from hachi.channels.base import ChannelAdapter, InboundMessage, OutboundMessage, SessionRunner
from hachi.channels.discord_gateway import (
    DEFAULT_DISCORD_INTENTS,
    DiscordGatewayCallbacks,
    DiscordGatewayClient,
    DiscordGatewayError,
)
from hachi.channels.polling import run_polling
from hachi.channels.registry import CHANNELS, ChannelSpec
from hachi.channels.router import ChannelRouter
from hachi.channels.slack_socket import (
    SlackSocketCallbacks,
    SlackSocketClient,
    SlackSocketEnvelope,
    SlackSocketError,
)
from hachi.channels.turns import ChannelTurns

__all__ = [
    "CHANNELS",
    "DEFAULT_DISCORD_INTENTS",
    "ChannelAdapter",
    "ChannelRouter",
    "ChannelSpec",
    "ChannelTurns",
    "DiscordGatewayCallbacks",
    "DiscordGatewayClient",
    "DiscordGatewayError",
    "InboundMessage",
    "OutboundMessage",
    "SessionRunner",
    "SlackSocketCallbacks",
    "SlackSocketClient",
    "SlackSocketEnvelope",
    "SlackSocketError",
    "run_polling",
]
