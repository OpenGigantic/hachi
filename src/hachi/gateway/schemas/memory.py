"""Request and response models for the ``/memory`` routes."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class MemoryFactAddRequest(BaseModel):
    """Body for POST /memory/facts."""

    group: str  # "core_memory" | "user_profile" | "agent_profile"
    text: str


class SourceMessageItem(BaseModel):
    """A message that taught Hachi a fact, or that Hachi no longer uses."""

    session_id: str
    said_at: datetime
    text: str | None  # None when the message is in another caller's conversation.


class SourceMessageList(BaseModel):
    """Body of GET /memory/facts/{fact_id}/sources and of GET /memory/forgotten."""

    items: list[SourceMessageItem]


class ErasedMessages(BaseModel):
    """Body of DELETE /memory/forgotten."""

    erased: int


class TaughtFactItem(BaseModel):
    """A fact that only one conversation taught."""

    id: str
    text: str


class TaughtFactList(BaseModel):
    """Body of GET /sessions/{session_id}/facts."""

    items: list[TaughtFactItem]
