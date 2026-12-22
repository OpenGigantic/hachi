"""Move an open session to the agent that replaces the one it started with."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession


def carry_session(old: AgentSession, fresh: AgentSession, *, conversation: bool) -> None:
    """Give *fresh* what the session that it takes over from *old* already has.

    That is the place where its messages come from and, with *conversation*, what the user
    and Hachi said to each other. Tool calls and their results stay behind. They can belong
    to a turn that is still running, and a model rejects a call without its result.

    Args:
        old: The agent that has the session.
        fresh: The agent that continues it.
        conversation: Whether *fresh* gets the messages too.
    """
    fresh.surface = getattr(old, "surface", "cli")
    if not conversation:
        return
    fresh.memory.seed_history(
        [
            message
            for message in old.memory.history
            if message.role in ("user", "assistant") and isinstance(message.content, str)
        ]
    )
