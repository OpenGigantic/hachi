"""Request models for the channel webhook route."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChannelInboundRequest(BaseModel):
    """A message that a channel webhook delivers from an external service."""

    sender_id: str
    text: str
    sender_name: str = ""
    message_id: str = Field(
        default="",
        max_length=256,
        description=(
            "The service's own id for the message, such as Slack's event_id. "
            "Hachi runs a message with the same id only once."
        ),
    )


class ChannelInboundResponse(BaseModel):
    """The answer to an inbound message."""

    channel: str
    recipient_id: str
    reply: str = Field(description="What to send to the sender. Send nothing if it is empty.")
    duplicate: bool = Field(
        default=False, description="Whether Hachi had already accepted a message with this id."
    )
