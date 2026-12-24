"""The core of the in-process gateway runtime: its sessions and their events."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import asdict
from itertools import chain
from typing import TYPE_CHECKING, Any, TypeVar

from hachi.cli.gateway_runtime._conversation import (
    carry_session,
    catch_up,
    session_state_of,
    share_events,
)
from hachi.cli.gateway_runtime._deleted_session import forget_late_writes, forget_session
from hachi.cli.gateway_runtime._ownership import run_with_session_store
from hachi.cli.gateway_runtime._turn_gate import TurnGate
from hachi.core.config import get_hachi_paths
from hachi.core.security import get_approval_registry
from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import ConnectRequest, GatewayEvent, GatewayProtocolError
from hachi.gateway.orchestrator import LAST_TURN_SECONDS, AgentSession, boot_agent
from hachi.gateway.schedule_service import ScheduleService

_logger = logging.getLogger(__name__)
_T = TypeVar("_T")


def _shutdown_agent(
    agent: AgentSession,
    session_id: str | None,
    reason: str,
) -> None:
    """Best-effort agent shutdown with explicit failure logging."""
    global _GATEWAY_RESIDENT_WORKER  # noqa: PLW0603
    if getattr(agent, "_resident_worker", None) is _GATEWAY_RESIDENT_WORKER:
        _GATEWAY_RESIDENT_WORKER = None  # It ends with its agent, so it isn't dead (BB-703).
    try:
        agent.shutdown()
    except Exception:  # Best-effort cleanup must not mask the lifecycle outcome.
        _logger.warning(
            "Agent shutdown failed for session %r during %s",
            session_id,
            reason,
            exc_info=True,
        )


if TYPE_CHECKING:
    from hachi.jobs import ResidentWorkerThread


#: The ResidentWorkerThread the runtime starts once an agent session boots.
#: ``_gateway_readiness_probe`` in ``cli/main.py`` reads it to check the worker is alive.
_GATEWAY_RESIDENT_WORKER: ResidentWorkerThread | None = None


def resident_worker() -> ResidentWorkerThread | None:
    """Return the worker of the agent that started last, or None if that agent has ended."""
    return _GATEWAY_RESIDENT_WORKER


#: The runtime the running gateway serves, so cold-start resume
#: (``hachi.core.runtime.resume``) can rehydrate a session in it.
_ACTIVE_RUNTIME: _RuntimeBase | None = None


def active_runtime() -> _RuntimeBase | None:
    """Return the runtime the running gateway serves, or None outside a gateway."""
    return _ACTIVE_RUNTIME


def set_active_runtime(runtime: _RuntimeBase | None) -> None:
    """Record the runtime the gateway serves, for cold-start resume.

    Args:
        runtime: The runtime the gateway just started serving, or None to clear it
            once that runtime has shut down.
    """
    global _ACTIVE_RUNTIME  # noqa: PLW0603
    _ACTIVE_RUNTIME = runtime


class _RuntimeBase:
    """The runtime's sessions and their events, shared by every mixin."""

    _MEMORY_GROUPS: frozenset[str] = frozenset({"core_memory", "user_profile", "agent_profile"})
    _CRED_PREFIX = "cred:"

    def __init__(self, on_event: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self._on_event = on_event
        self._agents: dict[str, AgentSession] = {}
        self._agents_lock = threading.Lock()
        # Per-session chat serialization.
        # Concurrent chat() calls for the SAME session race on shared agent state
        # and memory writes.  A per-session lock serializes them while leaving
        # DIFFERENT sessions fully concurrent.
        # _chat_locks is guarded by _agents_lock for creation/deletion.
        self._chat_locks: dict[str, threading.Lock] = {}
        self._session_lifecycle_tokens: dict[str, object] = {}
        self._resuming: dict[str, Future[AgentSession | None]] = {}  # Same guard.
        self._retiring_agents: dict[object, list[tuple[AgentSession, str, str]]] = {}
        # Set by _start_gateway_server so the first session boot resumes it.
        self._pending_resume_session_id: str | None = None
        # Authoring state: pending patches and revert snapshots, per instance.
        self._pending_proposals: dict[str, str] = {}
        self._revert_snapshots: dict[str, str] = {}
        self._authoring_lock = threading.Lock()
        self._schedules = ScheduleService(boot_agent, on_event)
        self.gate = TurnGate()

    def _replace_agent(
        self,
        session_id: str,
        agent: AgentSession,
        previous: AgentSession | None,
        session_lock: threading.Lock,
        reason: str,
    ) -> None:
        """Make *agent* the session's agent. The caller holds ``_agents_lock``.

        The previous one retires in the same step, because it can still answer a message, and
        what ends the session has to find it at any moment (BB-580).
        """
        self._agents[session_id] = agent
        if previous is not None:
            share_events(previous, agent)
            self._retiring_agents.setdefault(session_lock, []).append(
                (previous, session_id, reason)
            )

    def _shut_down_idle_agents(self, session_lock: threading.Lock) -> int:
        """Shut down the retired agents of a session, and return how many there were.

        It does nothing while a turn still runs. The end of that turn calls this again.
        """
        with self._agents_lock:
            if not session_lock.acquire(blocking=False):
                return 0
            session_lock.release()  # A later turn takes the session's agent, not a retired one.
            pending = self._retiring_agents.pop(session_lock, [])
        self._shutdown_retired_agents(pending)
        forget_late_writes((agent, session_id) for agent, session_id, _reason in pending)
        return len(pending)

    def _agents_of(self, session_id: str) -> list[AgentSession]:
        """Return the session's agent and the retired ones. The caller holds ``_agents_lock``.

        A retired one can still answer a message that came before it was replaced.
        """
        agents = [*self._retired(), *((agent, name) for name, agent in self._agents.items())]
        return [agent for agent, name in agents if name == session_id]

    def _every_agent(self) -> list[AgentSession]:
        """Return the agents of all sessions, retired ones first. Hold ``_agents_lock``."""
        return [*(agent for agent, _session_id in self._retired()), *self._agents.values()]

    def _retired(self) -> list[tuple[AgentSession, str]]:
        """Return the retired agents, each with its session. Hold ``_agents_lock``."""
        entries = chain.from_iterable(self._retiring_agents.values())
        return [(agent, session_id) for agent, session_id, _reason in entries]

    @staticmethod
    def _shutdown_retired_agents(
        retired: list[tuple[AgentSession, str, str]],
    ) -> None:
        """Shut down agents retired from one session lock."""
        for agent, session_id, reason in retired:
            _shutdown_agent(agent, session_id, reason)

    def _remove_failed_boot_state(
        self,
        session_id: str,
        lifecycle_token: object,
        session_lock: threading.Lock,
        *,
        created_lifecycle_token: bool,
        created_session_lock: bool,
    ) -> None:
        """Remove this boot's unpublished session state after a failed boot."""
        if not created_lifecycle_token and not created_session_lock:
            return

        with self._agents_lock:
            if (
                session_id in self._agents
                or self._session_lifecycle_tokens.get(session_id) is not lifecycle_token
                or self._chat_locks.get(session_id) is not session_lock
            ):
                return

            if created_lifecycle_token:
                self._session_lifecycle_tokens.pop(session_id, None)
            if created_session_lock:
                self._chat_locks.pop(session_id, None)

    def _boot_session_agent(
        self, session_id: str, resume_session_id: str | None = None
    ) -> AgentSession:
        """Boot a fresh agent, optionally replaying *resume_session_id* history."""
        agent = boot_agent(
            on_event=self._on_event,
            resume_session_id=resume_session_id,
            session_id=session_id,
        )
        # Expose the resident worker to the module-level readiness probe so it
        # can check worker liveness without coupling probe ↔ runtime instance.
        global _GATEWAY_RESIDENT_WORKER  # noqa: PLW0603
        worker = getattr(agent, "_resident_worker", None)
        if worker is not None:
            _GATEWAY_RESIDENT_WORKER = worker
        return agent

    def _get_agent(self, session_id: str) -> AgentSession:
        with self._agents_lock:
            agent = self._agents.get(session_id)
        if agent is None:
            self.gate.check()
            raise GatewayProtocolError("Unknown session_id")
        return agent

    def register_connection(
        self,
        session_id: str,
        req: ConnectRequest,
        resume_session_id: str | None = None,
    ) -> None:
        """Boot and register an agent while preserving session turn ordering.

        Replacements keep the session lock, so queued turns use the current
        agent after acquiring it.

        Args:
            session_id: The gateway session being registered.
            req: The client's request, which says where the session's messages come from.
            resume_session_id: Prior session to replay, if any.

        Raises:
            GatewayUnavailableError: If Hachi is stopping, or began to while the agent booted.
        """
        self.gate.check()
        with self._agents_lock:
            if resume_session_id is None:
                pending = self._pending_resume_session_id
                if pending and not self._agents:
                    self._pending_resume_session_id = None
                    resume_session_id = pending

            lifecycle_token = self._session_lifecycle_tokens.get(session_id)
            created_lifecycle_token = lifecycle_token is None
            if lifecycle_token is None:
                lifecycle_token = object()
                self._session_lifecycle_tokens[session_id] = lifecycle_token
            previous_agent = self._agents.get(session_id)
            session_lock = self._chat_locks.get(session_id)
            created_session_lock = session_lock is None
            if session_lock is None:
                session_lock = threading.Lock()
                self._chat_locks[session_id] = session_lock

        try:
            agent = self._boot_session_agent(session_id, resume_session_id=resume_session_id)
            agent.surface = req.surface if req else "cli"
        except Exception:
            self._remove_failed_boot_state(
                session_id,
                lifecycle_token,
                session_lock,
                created_lifecycle_token=created_lifecycle_token,
                created_session_lock=created_session_lock,
            )
            raise

        with self._agents_lock:
            installed = (
                self._session_lifecycle_tokens.get(session_id) is lifecycle_token
                and self._agents.get(session_id) is previous_agent
                and self._chat_locks.get(session_id) is session_lock
                and not self.gate.is_closed
            )
            if installed:
                self._replace_agent(
                    session_id, agent, previous_agent, session_lock, "connection replacement"
                )

        if installed:
            self._shut_down_idle_agents(session_lock)
        else:
            _shutdown_agent(agent, session_id, "stale connection registration")
            self.gate.check()

    def close_connection(self, session_id: str) -> None:
        """Deregister a session and defer shutdown until its active turn ends.

        Cancellation is cooperative: the execution loop may finish its current
        LLM chunk or tool call before stopping. If a turn is active, its chat
        call shuts the agent down after releasing the session lock.
        """
        with self._agents_lock:
            answering = self._agents_of(session_id)
            agent = self._agents.pop(session_id, None)
            session_lock = self._chat_locks.pop(session_id, None)
            self._session_lifecycle_tokens.pop(session_id, None)
            if agent is not None and session_lock is not None:
                self._retiring_agents.setdefault(session_lock, []).append(
                    (agent, session_id, "connection close")
                )

        if agent is None:
            return

        try:
            for each in answering:
                each.loop.cancel()
            get_approval_registry().deny_session(session_id, "the session was closed")
        except Exception:  # Retirement must still be scheduled.
            _logger.warning(
                "Failed to signal cancellation while closing session %r",
                session_id,
                exc_info=True,
            )

        if session_lock is None:
            _shutdown_agent(agent, session_id, "connection close")
        else:
            self._shut_down_idle_agents(session_lock)

    def rehydrate_session(self, session_id: str) -> AgentSession | None:
        """Restore a gateway session by replaying its stored transcript.

        Called after a gateway restart when the live-session map has no entry.
        The fresh agent is registered under the same session id for later requests.

        Returns:
            The registered agent, or None if boot fails or closure wins the race.

        Raises:
            GatewayUnavailableError: If Hachi is stopping, or began to while the agent booted.
        """
        self.gate.check()
        with self._agents_lock:
            lifecycle_token = self._session_lifecycle_tokens.get(session_id)
            created_lifecycle_token = lifecycle_token is None
            if lifecycle_token is None:
                lifecycle_token = object()
                self._session_lifecycle_tokens[session_id] = lifecycle_token
            previous_agent = self._agents.get(session_id)
            session_lock = self._chat_locks.get(session_id)
            created_session_lock = session_lock is None
            if session_lock is None:
                session_lock = threading.Lock()
                self._chat_locks[session_id] = session_lock

        try:
            agent = self._boot_session_agent(session_id, resume_session_id=session_id)
        except Exception:  # Boot failures are logged and returned to the caller.
            self._remove_failed_boot_state(
                session_id,
                lifecycle_token,
                session_lock,
                created_lifecycle_token=created_lifecycle_token,
                created_session_lock=created_session_lock,
            )
            _logger.warning(
                "rehydrate_session: failed to boot agent for session %r",
                session_id,
                exc_info=True,
            )
            return None

        with self._agents_lock:
            installed = (
                self._session_lifecycle_tokens.get(session_id) is lifecycle_token
                and self._agents.get(session_id) is previous_agent
                and self._chat_locks.get(session_id) is session_lock
                and not self.gate.is_closed
            )
            if installed:
                self._replace_agent(
                    session_id, agent, previous_agent, session_lock, "rehydration replacement"
                )

        if installed:
            self._shut_down_idle_agents(session_lock)
            return agent

        _shutdown_agent(agent, session_id, "stale session rehydration")
        self.gate.check()
        return None

    def _reload_agents(self) -> None:
        """Reboot cached agents so provider changes apply to live sessions.

        Replacements keep each session's conversation and chat lock, so queued turns
        use the current agent. Failed boots leave the current agent in place.
        """
        with self._agents_lock:
            sessions = list(self._agents.items())

        for session_id, old in sessions:
            with self._agents_lock:
                session_lock = self._chat_locks.get(session_id)
            if session_lock is None:
                continue

            try:
                fresh = self._boot_session_agent(session_id)
            except Exception:  # A failed boot leaves the existing agent usable.
                _logger.warning(
                    "Failed to reload agent for session %r",
                    session_id,
                    exc_info=True,
                )
                continue

            carry_session(old, fresh)
            with self._agents_lock:
                replaced = self._agents.get(session_id) is old and not self.gate.is_closed
                if replaced:
                    self._replace_agent(
                        session_id, fresh, old, session_lock, "agent reload replacement"
                    )

            if replaced:
                self._shut_down_idle_agents(session_lock)
            else:
                # This fresh agent was never published. No chat can be using it.
                _shutdown_agent(fresh, session_id, "stale agent reload")

    def chat(self, session_id: str, prompt: str) -> str:
        """Send *prompt* to the session's agent and return the reply.

        Concurrent calls for the **same** session are serialized via a per-session
        lock so agent state and memory writes are never interleaved. Calls for
        **different** sessions proceed concurrently (each session has its own lock).
        The current agent is read after acquiring the lock so a queued call can
        run on a replacement installed during a reload. A closed session or a
        new session generation is rejected.
        """
        with self._agents_lock:
            registered = self._agents.get(session_id)
            session_lock = self._chat_locks.get(session_id)

            if registered is None:
                raise GatewayProtocolError("Unknown session_id")
            if session_lock is None:
                raise GatewayProtocolError("Session lock unavailable")

        try:
            with session_lock:
                with self._agents_lock:
                    if self._chat_locks.get(session_id) is not session_lock:
                        raise GatewayProtocolError("Unknown session_id")
                    agent = self._agents.get(session_id)
                    if agent is None:
                        raise GatewayProtocolError("Unknown session_id")

                try:
                    return agent.chat(prompt)
                finally:
                    with self._agents_lock:
                        current = self._agents.get(session_id)
                    if current is not None and current is not agent:
                        catch_up(current)
        finally:
            self._shut_down_idle_agents(session_lock)

    def interrupt_session(self, session_id: str) -> dict[str, Any]:
        """Stop the live session's turn within about a second.

        A wait for the model ends at once, and so does a wait for an approval, which is
        denied. Thread-safe; safe to call even when no turn is in progress.

        Args:
            session_id: The gateway session to interrupt.

        Returns:
            ``{"interrupted": True}`` when the signal was delivered;
            ``{"interrupted": False}`` when the session is not found.
        """
        with self._agents_lock:
            if session_id not in self._agents:
                return {"interrupted": False}
            agents = self._agents_of(session_id)
        try:
            for agent in agents:
                agent.loop.cancel()
            get_approval_registry().deny_session(session_id, "the turn was interrupted")
            return {"interrupted": True}
        except Exception:  # Cancellation failures are reported as a false result.
            _logger.warning(
                "Failed to interrupt session %r",
                session_id,
                exc_info=True,
            )
            return {"interrupted": False}

    def read_events(self, session_id: str, after: int, limit: int) -> list[GatewayEvent]:
        snapshots = self._get_agent(session_id).snapshot_events_since(after, limit)
        return [
            GatewayEvent(
                sequence=snap.sequence,
                event_type=snap.name,
                payload=snap.payload,
                time=snap.timestamp,
                turn_id=snap.turn_id,
            )
            for snap in snapshots
        ]

    def session_state(self, session_id: str) -> dict[str, Any]:
        """Return what the session does, and what it has cost."""
        agent = self._get_agent(session_id)
        with self._agents_lock:
            agents = self._agents_of(session_id)
        return asdict(session_state_of(agent, agents))

    def _with_session_store(
        self, fn: Callable[[SessionStore], _T], *, create_if_missing: bool = True
    ) -> _T | None:
        return run_with_session_store(
            self._agents_lock,
            self._agents,
            get_hachi_paths,
            fn,
            create_if_missing=create_if_missing,
        )

    def recent_sessions(self, limit: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agents = list(self._agents.values())
        for agent in agents:
            if callable(getattr(agent, "query_recent_sessions", None)):
                return [dict(item) for item in agent.query_recent_sessions(limit=limit)]
        # BB-13: fall back to SQLite when no agent is booted yet.
        rows = self._with_session_store(lambda s: [dict(i) for i in s.get_recent_sessions(limit)])
        return rows if rows is not None else []

    def session_messages(self, session_id: str, limit: int = 500) -> list[dict[str, Any]]:
        """Return the stored transcript for a session, live or past. Used by resume."""
        with self._agents_lock:
            agents = list(self._agents.values())
        for agent in agents:
            if callable(getattr(agent, "query_session_messages", None)):
                return [dict(i) for i in agent.query_session_messages(session_id, limit=limit)]
        # BB-34: fall back to SQLite on cold start before the first turn.
        rows = self._with_session_store(
            lambda s: [dict(i) for i in s.get_session_messages(session_id, limit=limit)]
        )
        return rows if rows is not None else []

    def delete_session_record(self, session_id: str) -> bool:
        """Permanently delete a persisted session from the store. True if it existed."""
        return forget_session(session_id)

    def runtime_events(self, session_id: str | None, limit: int) -> list[dict[str, Any]]:
        if session_id:
            agent = self._get_agent(session_id)
            events = agent.snapshot_runtime_events(limit=limit)
            return [asdict(event) for event in events]

        all_events: list[dict[str, Any]] = []
        with self._agents_lock:
            agents = list(self._agents.values())
        for agent in agents:
            all_events.extend(asdict(event) for event in agent.snapshot_runtime_events(limit=limit))
        all_events.sort(key=lambda item: str(item.get("timestamp", "")))
        return all_events[-limit:]

    def begin_shutdown(self) -> None:
        """Take nothing new, and stop every turn, before anything waits for one (BB-560)."""
        self.gate.close()
        self._schedules.request_stop()
        with self._agents_lock:
            agents = self._every_agent()
        for agent in agents:
            agent.end_turns()

    def shutdown(self) -> None:
        """Stop every turn, save it, and shut down the agents.

        A message that came in before gets its answer, which says that Hachi stopped.
        """
        self.begin_shutdown()
        self._schedules.stop()
        self.gate.wait_until_empty(LAST_TURN_SECONDS)
        with self._agents_lock:
            agents = self._every_agent()
            retired = self._retired()
            self._agents.clear()
            self._retiring_agents.clear()
        # A retired agent saves its turn before the agent that has its session now ends it.
        for agent in agents:
            _shutdown_agent(agent, None, "runtime shutdown")
        forget_late_writes(retired)
