"""The chat channels Hachi can talk through, one registration line each.

Adding a channel means adding its adapter module under ``hachi/channels`` and one
line to ``CHANNELS``. Each entry's ``adapter`` factory imports its module only when
called, so listing a channel loads nothing it doesn't need.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from hachi.channels.base import ChannelAdapter
    from hachi.integrations.messaging.discord import DiscordSender
    from hachi.integrations.messaging.slack import SlackSender

# How a channel's inbound messages reach Hachi: the adapter polls for them, or the
# platform posts them to a webhook (the gateway's /channels/{channel}/inbound or the
# channel's own receiver).
Inbound = Literal["poll", "webhook"]


@dataclass(frozen=True, slots=True)
class ChannelSpec:
    """One chat channel: how its messages arrive and how to build its adapter.

    Attributes:
        name: The channel's name, which is also its adapter's ``name``.
        inbound: Whether the adapter polls for inbound messages or they arrive by webhook.
        adapter: Builds the channel's adapter from what that channel needs, such as a
            bot token or a sender.
    """

    name: str
    inbound: Inbound
    adapter: Callable[..., ChannelAdapter]


def _telegram(token: str) -> ChannelAdapter:
    from hachi.channels.telegram import TelegramAdapter
    from hachi.core.config import get_hachi_paths

    return TelegramAdapter(
        token,
        offset_path=get_hachi_paths().telegram_offset_file,
        defer_commit=True,
    )


def _whatsapp() -> ChannelAdapter:
    from hachi.channels.whatsapp import WhatsAppAdapter

    return WhatsAppAdapter()


def _slack(sender: SlackSender) -> ChannelAdapter:
    from hachi.channels.slack import SlackAdapter

    return SlackAdapter(sender)


def _discord(sender: DiscordSender) -> ChannelAdapter:
    from hachi.channels.discord import DiscordAdapter

    return DiscordAdapter(sender)


CHANNELS: Mapping[str, ChannelSpec] = MappingProxyType(
    {
        spec.name: spec
        for spec in (
            ChannelSpec(name="telegram", inbound="poll", adapter=_telegram),
            ChannelSpec(name="whatsapp", inbound="webhook", adapter=_whatsapp),
            ChannelSpec(name="slack", inbound="webhook", adapter=_slack),
            ChannelSpec(name="discord", inbound="webhook", adapter=_discord),
        )
    }
)
