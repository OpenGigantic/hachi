"""Request and response models for the ``/sessions`` routes."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator

from hachi.core.agent import TurnOutcome
from hachi.gateway.control_plane import PROTOCOL_VERSION
from hachi.gateway.turns import TURN_ID_PATTERN


class SessionCreateRequest(BaseModel):
    """Open a session for a client surface, such as the TUI or the web UI."""

    client_id: str
    surface: str
    protocol_version: str = PROTOCOL_VERSION
    capabilities: list[str] = Field(default_factory=list)


class SessionCreateResponse(BaseModel):
    """The new session's id and the capabilities the gateway offers."""

    accepted: bool
    session_id: str
    protocol_version: str
    server_capabilities: list[str]


class SessionMessageRequest(BaseModel):
    """A user message for a session, with optional attachments."""

    prompt: str
    attachment_ids: list[str] = []
    # Optional ingress idempotency token. When supplied (preferably via the
    # ``Idempotency-Key`` HTTP header, with this body field as a fallback), a duplicate
    # POST with the same key replays the prior turn's response instead of re-running the
    # turn (no double spend / duplicate side effects). The header takes precedence.
    idempotency_key: str | None = None
    # The turn_id of an earlier reply's turn. The conversation is first rewound to just
    # before that turn, so this message replaces it and everything after it.
    rewind_to_turn_id: str | None = Field(default=None, pattern=TURN_ID_PATTERN)

    @model_validator(mode="after")
    def reject_rewind_with_slash_command(self) -> SessionMessageRequest:
        """Refuse a rewind on a slash command, which runs no turn to replace one with."""
        if self.rewind_to_turn_id is not None and self.prompt.strip().startswith("/"):
            raise ValueError("A slash command can't rewind the conversation.")
        return self


class SessionMessageResponse(BaseModel):
    """The agent's reply to a message."""

    response: str
    # Optional: the normal chat path returns the resolved session_id, but
    # synthetic slash-command replies (e.g. /model, /help) omit it. The client
    # already knows which session it posted to, so echoing it back (and risking a
    # literal "None") is noise. Excluded from the payload when None via the
    # route's response_model_exclude_none.
    session_id: str | None = None
    # How the turn ended, and what to show when ``response`` isn't an answer from the model:
    # why there is none, and what to do next. A slash command has neither.
    outcome: TurnOutcome | None = None
    notice: str | None = None
    # The id of the turn that produced the reply, as its events name it. Slash-command
    # replies run no turn and omit it.
    turn_id: str | None = None


class GatewayEventPayload(BaseModel):
    """One event from a session's event stream."""

    sequence: int
    event_type: str
    payload: dict[str, Any]
    time: str
    # The turn that ran when it happened. None between turns, and in what older versions saved.
    turn_id: str | None = None


class SessionEventsResponse(BaseModel):
    """A page of session events, with the sequence number to read from next."""

    session_id: str
    events: list[GatewayEventPayload]
    next_sequence: int


class ConversationMatch(BaseModel):
    """A saved conversation, with a part of a message in it that matches a search."""

    session_id: str
    title: str | None = None
    excerpt: str
    said_at: datetime


class ConversationSearchResponse(BaseModel):
    """The conversations that a search found."""

    results: list[ConversationMatch]


class SessionCloseResponse(BaseModel):
    """Whether the session closed."""

    session_id: str
    closed: bool


class SessionInterruptResponse(BaseModel):
    """Response for POST /sessions/{session_id}/interrupt."""

    interrupted: bool


class AlwaysAllowRequest(BaseModel):
    """Body for POST /sessions/{id}/permissions/always-allow (G1-T4)."""

    request: str
    action: str


class SessionForkRequest(BaseModel):
    """Body for POST /sessions/{session_id}/fork."""

    up_to_turn_id: str | None = Field(default=None, pattern=TURN_ID_PATTERN)
    title: str | None = Field(default=None, max_length=200)


class SessionForkResponse(BaseModel):
    """Response for POST /sessions/{session_id}/fork."""

    session_id: str
    source_session_id: str
    title: str
    message_count: int
    turn_count: int
