"""Move an open session to the agent that replaces the one it started with."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.llm import Message
from hachi.gateway._session_conversation import count_other_turns

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession


def carry_session(old: AgentSession, fresh: AgentSession) -> None:
    """Give *fresh* what the session that it takes over from *old* already has.

    That is the place where its messages come from, and what the user and Hachi said to each
    other, which replaces what *fresh* loaded when it started. Tool calls and their results
    stay behind. They can belong to a turn that is still running, and a model rejects a call
    without its result.

    *fresh* gets the messages again before its first turn, because *old* can still be
    answering now (BB-379).

    Args:
        old: The agent that has the session.
        fresh: The agent that continues it.
    """
    _hand_over(old, fresh)
    fresh.before_first_turn = _Takeover(old, fresh)


@dataclass(frozen=True, slots=True)
class _Takeover:
    """What an agent does before its first turn in a session that another agent had."""

    old: AgentSession
    fresh: AgentSession

    def __call__(self) -> None:
        count_other_turns(self.fresh)
        _hand_over(self.old, self.fresh)
        self.fresh.before_first_turn = None


def _hand_over(old: AgentSession, fresh: AgentSession) -> None:
    # An agent that was replaced before its first turn never got the last messages.
    while isinstance(old.before_first_turn, _Takeover):
        old = old.before_first_turn.old
    fresh.surface = getattr(old, "surface", "cli")
    fresh.memory.reset()
    fresh.memory.seed_history(
        [
            Message(role=message.role, content=text)
            for message in old.memory.history
            if message.role in ("user", "assistant") and (text := _text(message))
        ]
    )


def _text(message: Message) -> str:
    """Return what a message says, or nothing if it holds a tool call or a tool's result."""
    if isinstance(message.content, str):
        return message.content
    if any(block.get("type") in ("tool_use", "tool_result") for block in message.content):
        return ""
    return "\n".join(block["text"] for block in message.content if block.get("type") == "text")
