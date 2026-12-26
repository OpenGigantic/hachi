"""Core contracts shared by every chat channel."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

# A SessionRunner turns (session_key, user_text) into the agent's reply text.
# Production runners map the session_key to a persistent AgentSession; tests pass
# a trivial function. Keeping this a plain callable keeps the router decoupled
# from the (heavy, credentialed) agent runtime.
SessionRunner = Callable[[str, str], str]


@dataclass(slots=True)
class InboundMessage:
    """A message received from an external channel.

    Attributes:
        channel: The channel's name, such as ``telegram``.
        sender_id: A stable id of the person or chat within the channel.
        text: What the sender wrote.
        sender_name: The name to show for the sender.
        message_id: The platform's id for this delivery, which stays the same when it
            delivers the message again. Empty if it gives none.
        notice: What to answer without starting a turn, for a message that Hachi can't
            work on. Empty for every other message.
    """

    channel: str
    sender_id: str
    text: str
    sender_name: str = ""
    message_id: str = ""
    notice: str = ""


EDITED_NOTICE = (
    "You edited a message. Hachi works only on new messages, so it didn't act on the change. "
    "Send the changed text as a new message."
)


def unreadable_notice(content: str, *, has_caption: bool) -> str:
    """Tell a sender that Hachi can't read what they sent, such as ``the photo``."""
    ignored = f"{content} or its caption" if has_caption else content
    return (
        f"Hachi reads only text here, so it didn't look at {ignored}. "
        "Send what you need as a text message."
    )


@dataclass(slots=True)
class OutboundMessage:
    """A reply to deliver back to a channel recipient."""

    channel: str
    recipient_id: str
    text: str


class MessageHandler(Protocol):
    """Takes the messages that a channel receives.

    :class:`~hachi.channels.router.ChannelRouter` answers at once, and
    :class:`~hachi.channels.turns.ChannelTurns` answers later from its own threads.
    """

    def dispatch(self, message: InboundMessage) -> OutboundMessage | None:
        """Handle one message, and return a reply to send now, if there is one."""
        ...


class ChannelAdapter(Protocol):
    """Transport for a specific chat platform.

    An adapter knows how to receive messages from and send messages to one
    platform. It delegates all reasoning to a :class:`~hachi.channels.router.ChannelRouter`.
    ``CHANNELS`` in :mod:`hachi.channels.registry` lists the installed adapters.
    """

    name: str

    def send(self, message: OutboundMessage) -> None:
        """Deliver a reply to the channel."""
        ...

    def poll_once(self) -> list[InboundMessage]:
        """Fetch any newly received messages (one batch)."""
        ...
