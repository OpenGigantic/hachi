"""Start an agent that carries on a saved conversation, once per session."""

from __future__ import annotations

from concurrent.futures import Future
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING

from hachi.cli.gateway_runtime._base import _RuntimeBase
from hachi.core.events import EVENTS_PER_RUN, SESSION_CHAT_STARTED, SESSION_PERSISTED
from hachi.core.runtime.resume import HonestResumeError
from hachi.gateway.control_plane import GatewayEvent, GatewayUnavailableError
from hachi.gateway.conversation_search import find_conversations
from hachi.gateway.saved_sessions import NoPlaceError
from hachi.jobs.queue import report_start
from hachi.jobs.scheduler import RunNotStartedError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from hachi.core.runtime.state import ScheduledRun
    from hachi.core.sessions import ReopenedSession, SavedSession
    from hachi.gateway.control_plane import ConnectRequest
    from hachi.gateway.orchestrator import AgentSession
    from hachi.gateway.schemas.sessions import ConversationMatch
    from hachi.gateway.session_view import SessionFilter


_SECONDS_BETWEEN_LOOKS = 2.0  # How often a task without a place looks for one.


def continue_task(
    runtime: _RuntimeBase, session_id: str, prompt: str, scheduled: ScheduledRun | None = None
) -> str | None:
    """Run the next turn of a task that waited, like a message in its conversation.

    Args:
        runtime: The runtime that has the conversation's agent, or can start it.
        session_id: The session of the task, by its gateway id or its saved id.
        prompt: What the task waited for.
        scheduled: The run of a schedule that the task belongs to, if it isn't a chat's.

    Returns:
        The reply, or None if nothing was started, because the agent can't boot or Hachi is
        stopping.

    Raises:
        HonestResumeError: If every place is taken by a chat that answers a message, or
            another scheduled run is in progress.
    """
    open_chat = runtime.open_for_task or partial(_open_without_clients, runtime)
    try:
        if scheduled is not None:
            with runtime.gate.message():
                return runtime._schedules.continue_run(scheduled, prompt)
        with open_chat(session_id) as gateway_id:
            report_start()
            return runtime.chat(gateway_id, prompt)
    except (NoPlaceError, RunNotStartedError) as exc:
        raise HonestResumeError(str(exc), _SECONDS_BETWEEN_LOOKS) from exc
    except GatewayUnavailableError:
        return None


@contextmanager
def _open_without_clients(runtime: _RuntimeBase, session_id: str) -> Iterator[str]:
    """Yield the id of a session's agent, started if there is none, without a control plane."""
    with runtime._agents_lock:
        is_live = session_id in runtime._agents
    if not is_live:
        agent = runtime.rehydrate_session(session_id)
        if agent is None:
            raise GatewayUnavailableError("The agent of the task could not be started.")
        with runtime._agents_lock:
            ids = [live for live, one in runtime._agents.items() if one is agent]
        session_id = ids[0] if ids else session_id
    yield session_id


def may_continue_task(runtime: _RuntimeBase, session_id: str) -> bool:
    """Return whether a runtime is the one to continue the tasks of a conversation.

    It isn't when it is stopping, or when another Hachi has the conversation open. A chat of
    ``hachi run --repl`` or ``hachi channel`` doesn't count, because it can't continue a task.

    Args:
        runtime: The runtime of this process.
        session_id: The session of the task, by its gateway id or its saved id.
    """
    if runtime.gate.is_closed:
        return False
    is_elsewhere = runtime._with_session_store(
        lambda store: store.links.is_open_elsewhere(session_id, least_run=1),
        create_if_missing=False,
    )
    return not is_elsewhere


class _ResumeMixin(_RuntimeBase):
    """Finds saved conversations, and starts one agent for each that is carried on."""

    def register_connection(
        self, session_id: str, req: ConnectRequest, resume_session_id: str | None = None
    ) -> None:
        """Boot and register an agent, and save where its client sends messages from."""
        super().register_connection(session_id, req, resume_session_id)
        if req:
            self._with_session_store(
                lambda store: store.links.save_surface(session_id, req.surface),
                create_if_missing=False,
            )

    def find_saved_session(self, session_id: str) -> SavedSession | None:
        """Return the conversation that a gateway id or a saved id names, or None."""
        return self._with_session_store(
            lambda store: store.links.find(session_id), create_if_missing=False
        )

    def read_saved_totals(self, saved_id: str) -> ReopenedSession | None:
        """Return where a saved conversation stands, with what it has cost, or None."""
        return self._with_session_store(
            lambda store: store.links.read(saved_id), create_if_missing=False
        )

    def search_saved_sessions(
        self, query: str, limit: int, may_see: SessionFilter
    ) -> list[ConversationMatch]:
        """Return the conversations that mention a text."""
        found = self._with_session_store(
            lambda store: find_conversations(store, query, limit, may_see),
            create_if_missing=False,
        )
        return found or []

    def mark_session_closed(self, saved_id: str) -> bool:
        """Mark a conversation as closed, and return whether it was open."""
        closed = self._with_session_store(
            lambda store: store.links.close(saved_id), create_if_missing=False
        )
        return bool(closed)

    def undo_session_close(self, saved_id: str) -> None:
        """Let a conversation be carried on again, because it couldn't be deleted."""
        self._with_session_store(
            lambda store: store.links.undo_close(saved_id), create_if_missing=False
        )

    def resume_saved_session(self, saved: SavedSession) -> AgentSession | None:
        """Return the agent of *saved*, started if there is none.

        Callers that arrive while it starts wait for the same agent.

        Returns:
            The agent, or None if it could not be started.
        """
        session_id = saved.gateway_id
        with self._agents_lock:
            live = self._agents.get(session_id)
            if live is not None:
                return live
            starting = self._resuming.get(session_id)
            is_first = starting is None
            if starting is None:
                starting = self._resuming[session_id] = Future()
        if not is_first:
            return starting.result()
        agent = None
        try:
            agent = super().rehydrate_session(session_id)
        finally:
            starting.set_result(agent)
            with self._agents_lock:
                del self._resuming[session_id]
        return agent

    def release_quiet_agent(self, gateway_id: str) -> Callable[[], object] | None:
        """Take the agent of a conversation out of use, unless it answers a message.

        Args:
            gateway_id: The conversation, by its gateway id.

        Returns:
            What ends the agent, which can take a moment, or None if it stays.
        """
        with self._agents_lock:
            agent = self._agents.get(gateway_id)
            session_lock = self._chat_locks.get(gateway_id)
            if agent is None or session_lock is None or session_lock.locked():
                return None
            del self._agents[gateway_id], self._chat_locks[gateway_id]
            self._session_lifecycle_tokens.pop(gateway_id, None)
            self._retiring_agents.setdefault(session_lock, []).append((agent, gateway_id, "rest"))
        return partial(self._shut_down_idle_agents, session_lock)

    def rehydrate_session(self, session_id: str) -> AgentSession | None:
        """Restore a session for a run that waited, in the agent that its clients use.

        Args:
            session_id: The session of the run, by its gateway id or its saved id.

        Returns:
            The agent, or None if it could not be started, or if a client closed the session
            in the meantime.
        """
        saved = self.find_saved_session(session_id)
        if saved is None:
            return super().rehydrate_session(session_id)
        agent = self.resume_saved_session(saved)
        current = self.find_saved_session(session_id)
        if current is None or current.is_closed:
            self.close_connection(saved.gateway_id)
            return None
        return agent

    def _boot_session_agent(
        self, session_id: str, resume_session_id: str | None = None
    ) -> AgentSession:
        """Boot an agent, which carries on its own conversation if it has one.

        It has one if both ids are the same, or if the agent replaces a live one, for example
        after the provider changed (BB-1441). The conversation is saved under another id.
        """
        with self._agents_lock:
            is_replacement = resume_session_id is None and session_id in self._agents
        if not is_replacement and resume_session_id != session_id:
            return super()._boot_session_agent(session_id, resume_session_id)

        saved = self.find_saved_session(session_id)
        if saved is None:
            return super()._boot_session_agent(session_id, resume_session_id)
        return super()._boot_session_agent(session_id, saved.saved_id)

    def unsaved_turn_events(self, gateway_id: str) -> list[GatewayEvent]:
        """Return the events of the last turn if its messages aren't saved.

        That is the turn that runs now, or one that failed.
        """
        with self._agents_lock:
            agent = self._agents.get(gateway_id)
        if agent is None:
            return []
        events = agent.snapshot_runtime_events(limit=EVENTS_PER_RUN)
        started = max(
            (i for i, event in enumerate(events) if event.name == SESSION_CHAT_STARTED),
            default=len(events),
        )
        turn = events[started:]
        if any(event.name == SESSION_PERSISTED for event in turn):
            return []
        return [
            GatewayEvent(event.sequence, event.name, event.payload, event.timestamp, event.turn_id)
            for event in turn
        ]
