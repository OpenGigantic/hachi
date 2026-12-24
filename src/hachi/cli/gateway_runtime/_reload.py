"""Replace the agents of the open chats, so that a saved setting applies to them."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from hachi.cli.gateway_runtime._conversation import carry_session
from hachi.gateway.control_plane import GatewayUnavailableError

if TYPE_CHECKING:
    from hachi.cli.gateway_runtime._base import _RuntimeBase
    from hachi.gateway.orchestrator import AgentSession

logger = logging.getLogger(__name__)


def reload_agents(runtime: _RuntimeBase) -> int:
    """Start a new agent for each open chat, one after the other.

    A new agent keeps the chat's conversation and its lock, so a message that waits uses the
    new one. When an agent can't start, the chat keeps the one it has.

    Args:
        runtime: The runtime that has the agents.

    Returns:
        How many chats keep the agent that they had, because the new one couldn't start.
    """
    with runtime._agents_lock:  # An agent that still starts isn't here. It sees the number.
        runtime.settings_number += 1
        sessions = list(runtime._agents.items())
    return [_reload_agent(runtime, session_id, old) for session_id, old in sessions].count(False)


def reload_for_access(runtime: _RuntimeBase) -> None:
    """Reload the agents after a change of what they may do, and say if one kept its rights.

    Args:
        runtime: The runtime that has the agents.

    Raises:
        GatewayUnavailableError: If the agent of a chat couldn't be replaced (BB-738).
    """
    left = runtime._reload_agents()
    if left:
        chats = "1 open chat" if left == 1 else f"{left} open chats"
        raise GatewayUnavailableError(
            f"The change is saved, but {chats} couldn't restart with it and can still do what"
            " was allowed before. Save it again, or restart Hachi."
        )


def _reload_agent(runtime: _RuntimeBase, session_id: str, old: AgentSession) -> bool:
    """Replace *old*, unless its chat was closed or went to rest while the others started.

    A chat that rests starts with the new settings when it is used again. To start an agent for
    it here could give it a new, empty conversation (BB-709).

    Returns:
        False if the new agent couldn't start, so the chat keeps *old*.
    """
    with runtime._agents_lock:
        session_lock = runtime._chat_locks.get(session_id)
        if session_lock is None or runtime._agents.get(session_id) is not old:
            return True
    saved_id = old.snapshot_session_state().session_id
    try:
        fresh = runtime._boot_session_agent(session_id, saved_id or None)
    except Exception:  # A failed boot leaves the existing agent usable.
        logger.warning("Failed to reload agent for session %r", session_id, exc_info=True)
        return False

    carry_session(old, fresh)
    with runtime._agents_lock:
        is_replaced = runtime._agents.get(session_id) is old and not runtime.gate.is_closed
        if is_replaced:
            runtime._replace_agent(session_id, fresh, old, session_lock, "agent reload replacement")
    if is_replaced:
        runtime._shut_down_idle_agents(session_lock)
    else:
        _discard(runtime, session_id, fresh, saved_id)
    return True


def _discard(runtime: _RuntimeBase, session_id: str, agent: AgentSession, saved_id: str) -> None:
    """End an agent that no message has reached, because its chat doesn't need it any more."""
    new_id = agent.snapshot_session_state().session_id
    runtime._shutdown_retired_agents([(agent, session_id, "stale agent reload")])
    if new_id != saved_id:  # The chat was deleted, so the agent has started a new conversation.
        runtime._with_session_store(
            lambda store: store.links.close(new_id), create_if_missing=False
        )
        return
    with runtime._agents_lock:
        is_open = session_id in runtime._agents
    if is_open:  # It came back before this agent started, whose end ended it (BB-720).
        runtime._with_session_store(
            lambda store: store.links.undo_end(saved_id), create_if_missing=False
        )
