"""Turn ids, and what a caller asks of one chat turn.

This module imports nothing from Hachi, because the control plane needs it and
``hachi.core.config`` imports the gateway package while the engine is still loading.
The rewind itself lives in ``hachi.gateway.turn_rewind``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol

TURN_ID_PATTERN = r"^[0-9a-f]{8}$"


def new_turn_id() -> str:
    """Return a fresh turn id: 8 lowercase hex characters, the id ADR-0005 traces by."""
    return uuid.uuid4().hex[:8]


@dataclass(frozen=True)
class TurnRequest:
    """What a caller asks of one chat turn beyond its prompt.

    Attributes:
        turn_id: The id the turn runs under, which the caller returns to its client.
        rewind_to: The id of an earlier turn to rewind to just before, first.
        request_id: The client's own id for the message, or None. The turn's first event
            names it, so that the client finds its turn before the reply arrives.
    """

    turn_id: str
    rewind_to: str | None = None
    request_id: str | None = None


class ChatHandler(Protocol):
    """Runs one chat turn for a session and returns the reply."""

    def __call__(self, session_id: str, prompt: str, *, turn: TurnRequest | None = None) -> str:
        """Run *prompt* in the session, under *turn* when the caller names it."""
        ...
