"""CHANNELS lists each chat channel once, and each entry builds an adapter that fits it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hachi.channels import CHANNELS
from hachi.integrations.messaging.discord import DiscordSender
from hachi.integrations.messaging.slack import SlackSender

if TYPE_CHECKING:
    from hachi.channels import ChannelAdapter


def _never_post(*_args: object) -> tuple[int, str]:
    raise AssertionError("an adapter posted while being built or polled")


def _build(name: str) -> ChannelAdapter:
    builders = {
        "telegram": lambda: CHANNELS["telegram"].adapter("123:fake-token"),
        "whatsapp": lambda: CHANNELS["whatsapp"].adapter(),
        "slack": lambda: CHANNELS["slack"].adapter(
            SlackSender(bot_token="xoxb-test", poster=_never_post)
        ),
        "discord": lambda: CHANNELS["discord"].adapter(
            DiscordSender(webhook_url="https://discord.com/api/webhooks/1/x", poster=_never_post)
        ),
    }
    return builders[name]()


def test_every_channel_is_registered_once_under_its_name() -> None:
    assert sorted(CHANNELS) == ["discord", "slack", "telegram", "whatsapp"]
    assert all(name == spec.name for name, spec in CHANNELS.items())
    assert [name for name, spec in CHANNELS.items() if spec.inbound == "poll"] == ["telegram"]


@pytest.mark.parametrize("name", sorted(CHANNELS))
def test_each_entry_builds_an_adapter_named_for_its_channel(name: str) -> None:
    assert _build(name).name == name


@pytest.mark.parametrize("name", [n for n, s in CHANNELS.items() if s.inbound == "webhook"])
def test_a_webhook_channel_never_polls(name: str) -> None:
    assert _build(name).poll_once() == []


def test_the_registry_cannot_be_changed() -> None:
    with pytest.raises(TypeError):
        CHANNELS["extra"] = CHANNELS["slack"]  # type: ignore[index]
