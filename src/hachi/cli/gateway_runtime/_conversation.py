"""Move an open session to the agent that replaces the one it started with."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession


def carry_session(old: AgentSession, fresh: AgentSession) -> None:
    """Give *fresh* what the session that it takes over from *old* already has.

    That is the place where its messages come from, and what the user and Hachi said to each
    other, which replaces what *fresh* loaded when it started. Tool calls and their results
    stay behind. They can belong to a turn that is still running, and a model rejects a call
    without its result.

    Args:
        old: The agent that has the session.
        fresh: The agent that continues it.
    """
    fresh.surface = getattr(old, "surface", "cli")
    fresh.memory.reset()
    fresh.memory.seed_history(
        [
            message
            for message in old.memory.history
            if message.role in ("user", "assistant") and isinstance(message.content, str)
        ]
    )
