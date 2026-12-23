"""Request and response models for the ``/memory`` routes."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class MemoryFactAddRequest(BaseModel):
    """Body for POST /memory/facts."""

    group: str  # "core_memory" | "user_profile" | "agent_profile"
    text: str


class FactSourceItem(BaseModel):
    """A message that taught Hachi a fact."""

    session_id: str
    said_at: datetime
    text: str | None  # None when the message is in another caller's conversation.


class FactSourceList(BaseModel):
    """Body of GET /memory/facts/{fact_id}/sources."""

    items: list[FactSourceItem]


class TaughtFactItem(BaseModel):
    """A fact that only one conversation taught."""

    id: str
    text: str


class TaughtFactList(BaseModel):
    """Body of GET /sessions/{session_id}/facts."""

    items: list[TaughtFactItem]
