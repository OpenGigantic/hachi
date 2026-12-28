"""Move an open session to the agent that replaces the one it started with."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from itertools import pairwise
from operator import attrgetter
from typing import TYPE_CHECKING

from hachi.core.llm import Message
from hachi.core.memory import separate_questions
from hachi.gateway._session_conversation import count_other_turns

if TYPE_CHECKING:
    from collections.abc import Iterator

    from hachi.core.events import SessionStateSnapshot
    from hachi.gateway.orchestrator import AgentSession

logger = logging.getLogger(__name__)

_SUSPENDING_TOOL = "core_suspend_workflow"
_SUSPENDED = "[workflow suspended: "  # The execution loop's result for that tool.


def carry_session(old: AgentSession, fresh: AgentSession) -> None:
    """Give *fresh* what the session that it takes over from *old* already has.

    That is the place where its messages come from, and what the user and Hachi said to each
    other, which replaces what *fresh* loaded when it started. Tool calls and their results
    stay behind. They can belong to a turn that is still running, and a model rejects a call
    without its result.

    *fresh* gets the messages again before its first turn, because *old* can still be
    answering now (BB-1441).

    Args:
        old: The agent that has the session.
        fresh: The agent that continues it.
    """
    _hand_over(old, fresh)
    fresh.before_first_turn = _Takeover(old, fresh)


def share_events(old: AgentSession, fresh: AgentSession) -> None:
    """Let *fresh* continue the event log of *old*, because the log belongs to the session.

    A client follows the session, not an agent. The turn that still runs in *old* goes on in
    the same log, with the numbers that the client expects (BB-580).
    """
    fresh._read_models.continue_in(old._read_models)
    fresh._read_models = old._read_models


def catch_up(fresh: AgentSession) -> None:
    """Give *fresh* the turn that has just ended in the agent that it replaces.

    Its first turn does this again. Until then the session would report neither the turn nor
    what it cost.

    Args:
        fresh: The session's agent, which has not run a turn yet.
    """
    if isinstance(fresh.before_first_turn, _Takeover):
        try:
            fresh.before_first_turn.catch_up()
        except Exception:  # The turn has its answer, which a failed report must not replace.
            logger.exception("A replaced agent's last turn isn't in its session's report")


def session_state_of(agent: AgentSession, agents: list[AgentSession]) -> SessionStateSnapshot:
    """Return what a session does, with what it has cost so far.

    Each agent counts from what the session had cost when that agent started, so the one that
    answers has the highest total.

    Args:
        agent: The session's agent.
        agents: The same one, and those that it replaces and that can still answer.
    """
    state = agent.snapshot_session_state()
    states = [state, *(each.snapshot_session_state() for each in agents if each is not agent)]
    spent = max(states, key=attrgetter("estimated_cost_usd"))
    return replace(
        state, total_tokens=spent.total_tokens, estimated_cost_usd=spent.estimated_cost_usd
    )


@dataclass(frozen=True, slots=True)
class _Takeover:
    """What an agent does before its first turn in a session that another agent had."""

    old: AgentSession
    fresh: AgentSession

    def __call__(self) -> None:
        self.catch_up()
        self.fresh.before_first_turn = None

    def catch_up(self) -> None:
        count_other_turns(self.fresh)
        _hand_over(self.old, self.fresh)


def _hand_over(old: AgentSession, fresh: AgentSession) -> None:
    # An agent that was replaced before its first turn never got the last messages.
    while isinstance(old.before_first_turn, _Takeover):
        old = old.before_first_turn.old
    fresh.surface = getattr(old, "surface", "cli")
    fresh._turn_log = old._turn_log  # An edit can still go back to a turn of *old*.
    fresh.memory.reset()
    # Without the steps of a turn that failed, its question comes right before the next one.
    fresh.memory.restore_conversation(separate_questions(_read_said(old.memory.history)))


def _read_said(history: list[Message]) -> Iterator[Message]:
    """Yield what the user and Hachi said to each other, without the steps of a turn."""
    nothing = Message(role="assistant", content="")
    for step, message in pairwise([nothing, *history]):
        if reason := _read_wait(step, message):
            yield Message(role="assistant", content=f"[WORKFLOW SUSPENDED] {reason}")
        elif message.role in ("user", "assistant") and (text := _text(message)):
            yield Message(role=message.role, content=text)


def _read_wait(step: Message, results: Message) -> str:
    """Return what a task waits for, if this step of its turn suspended it (BB-705).

    Only the tool that suspends a task can say so. The result of another one can hold any text.

    Args:
        step: The model's message with the tool calls.
        results: The message after it.
    """
    if isinstance(step.content, str) or isinstance(results.content, str):
        return ""
    waits = {block.get("id") for block in step.content if block.get("name") == _SUSPENDING_TOOL}
    for block in results.content:
        text = str(block.get("content"))
        if block.get("tool_use_id") in waits and text.startswith(_SUSPENDED):
            return text.removeprefix(_SUSPENDED).removesuffix("]")
    return ""


def _text(message: Message) -> str:
    """Return what a message says, or nothing if it holds a tool call or a tool's result."""
    if isinstance(message.content, str):
        return message.content
    if any(block.get("type") in ("tool_use", "tool_result") for block in message.content):
        return ""
    return "\n".join(block["text"] for block in message.content if block.get("type") == "text")
