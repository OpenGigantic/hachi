"""Forget a conversation that the user deleted, and what its last turn wrote afterwards."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from hachi.core.runtime.forgetting import forget_conversations, open_stores

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.gateway.orchestrator import AgentSession

logger = logging.getLogger(__name__)


def forget_session(saved_id: str) -> bool:
    """Delete a saved conversation with all that was made from it, and return whether it existed."""
    with open_stores() as stores:
        return bool(forget_conversations(stores, [saved_id]))


def forget_late_writes(ended: Iterable[tuple[AgentSession, str]]) -> None:
    """Forget what agents saved of conversations that were deleted while they answered.

    A deletion doesn't wait for the turn that runs. The turn then ends with a log entry, a
    digest, and jobs that hold its message (BB-471).

    Args:
        ended: The agents that have shut down, each with its gateway session's id.
    """
    for agent, gateway_id in ended:
        try:
            saved_id = agent.snapshot_session_state().session_id
            with open_stores() as stores:
                if stores.sessions.links.find(saved_id) is None:
                    forget_conversations(stores, [saved_id, gateway_id])
        except Exception:  # The turn has its answer, which a failed cleanup must not replace.
            logger.exception("The end of the deleted session %s wasn't forgotten", gateway_id)
