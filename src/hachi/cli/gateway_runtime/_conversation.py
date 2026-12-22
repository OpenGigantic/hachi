"""Move an open conversation to the agent that replaces the one it started with."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession


def carry_conversation(old: AgentSession, fresh: AgentSession) -> None:
    """Give *fresh* what the user and Hachi said to each other in *old*.

    Tool calls and their results stay behind. They can belong to a turn that is still
    running, and a model rejects a call without its result.

    Args:
        old: The agent that has the conversation.
        fresh: The agent that continues it.
    """
    fresh.memory.seed_history(
        [
            message
            for message in old.memory.history
            if message.role in ("user", "assistant") and isinstance(message.content, str)
        ]
    )
