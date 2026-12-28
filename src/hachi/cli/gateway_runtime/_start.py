"""Start the agent of a chat that opens, with the settings that are in force then."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.cli.gateway_runtime._base import _RuntimeBase
    from hachi.gateway.orchestrator import AgentSession


@dataclass(frozen=True, slots=True)
class _Opening:
    """A chat as it was when its agent began to start.

    Attributes:
        token: Stands for this life of the chat. One that is closed and opened gets another.
        lock: The lock that the turns of the chat take one after the other.
        previous: The agent that the new one replaces, if there is one.
        has_new_token: Whether the chat got the token just now.
        has_new_lock: Whether the chat got the lock just now.
    """

    token: object
    lock: threading.Lock
    previous: AgentSession | None
    has_new_token: bool
    has_new_lock: bool

    def is_wanted(self, runtime: _RuntimeBase, session_id: str) -> bool:
        """Return whether the chat still waits for the agent. Hold ``_agents_lock``."""
        return (
            self._is_open(runtime, session_id)
            and runtime._agents.get(session_id) is self.previous
            and not runtime.gate.is_closed
        )

    def undo(self, runtime: _RuntimeBase, session_id: str) -> None:
        """Forget what the chat got for an agent that couldn't start."""
        with runtime._agents_lock:
            if session_id in runtime._agents or not self._is_open(runtime, session_id):
                return
            if self.has_new_token:
                del runtime._session_lifecycle_tokens[session_id]
            if self.has_new_lock:
                del runtime._chat_locks[session_id]

    def _is_open(self, runtime: _RuntimeBase, session_id: str) -> bool:
        return (
            runtime._session_lifecycle_tokens.get(session_id) is self.token
            and runtime._chat_locks.get(session_id) is self.lock
        )


def start_agent(
    runtime: _RuntimeBase,
    session_id: str,
    resume_session_id: str | None,
    surface: str | None = None,
) -> AgentSession | None:
    """Start an agent, and make it the one of the chat.

    When a setting is saved while the agent starts, it can have the old one, such as a wider
    permission tier. Then another agent starts in its place, before a message can reach it
    (BB-719).

    Args:
        runtime: The runtime that keeps the agents.
        session_id: The chat.
        resume_session_id: The conversation to carry on, or None for a new one.
        surface: Where the messages come from, or None to keep what is saved.

    Returns:
        The agent, or None if nobody waits for it any more, because the chat was closed or got
        another agent, or because Hachi is stopping.
    """
    opening = _begin(runtime, session_id)
    outdated: AgentSession | None = None
    while True:
        settings = runtime.settings_number  # Before the agent reads them.
        try:
            agent = runtime._boot_session_agent(session_id, resume_session_id=resume_session_id)
        except Exception:
            opening.undo(runtime, session_id)
            raise
        finally:  # Its conversation has been carried on by now, so it doesn't end with it.
            if outdated is not None:
                _end(runtime, session_id, outdated)
        if surface is not None:
            agent.surface = surface
        with runtime._agents_lock:
            is_wanted = opening.is_wanted(runtime, session_id)
            is_current = runtime.settings_number == settings
            if is_wanted and is_current:
                runtime._replace_agent(
                    session_id, agent, opening.previous, opening.lock, "replacement"
                )
        if not is_wanted:
            _end(runtime, session_id, agent)
            return None
        if is_current:
            runtime._shut_down_idle_agents(opening.lock)
            return agent
        outdated = agent
        if resume_session_id is None:  # Another conversation to resume stays that one (BB-737).
            resume_session_id = agent.snapshot_session_state().session_id


def _begin(runtime: _RuntimeBase, session_id: str) -> _Opening:
    with runtime._agents_lock:
        token = runtime._session_lifecycle_tokens.get(session_id)
        lock = runtime._chat_locks.get(session_id)
        opening = _Opening(
            token=token or object(),
            lock=lock or threading.Lock(),
            previous=runtime._agents.get(session_id),
            has_new_token=token is None,
            has_new_lock=lock is None,
        )
        runtime._session_lifecycle_tokens[session_id] = opening.token
        runtime._chat_locks[session_id] = opening.lock
    return opening


def _end(runtime: _RuntimeBase, session_id: str, agent: AgentSession) -> None:
    runtime._shutdown_retired_agents([(agent, session_id, "start of another agent")])
