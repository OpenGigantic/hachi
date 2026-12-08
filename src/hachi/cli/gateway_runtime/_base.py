"""The core of the in-process gateway runtime: sessions, events, jobs, and schedules."""

from __future__ import annotations

import logging
import threading
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from hachi.core.config import (
    get_hachi_paths,
)
from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import ConnectRequest, GatewayEvent, GatewayProtocolError
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.jobs import ScheduleStore

_logger = logging.getLogger(__name__)


def _shutdown_agent(
    agent: AgentSession,
    session_id: str | None,
    reason: str,
) -> None:
    """Best-effort agent shutdown with explicit failure logging."""
    try:
        agent.shutdown()
    except Exception:  # noqa: BLE001 - cleanup must not mask lifecycle outcome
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
    """Return the resident worker the runtime started, or None before a session boots."""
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
    """The runtime's sessions, events, jobs, and schedules, shared by every mixin."""

    _MEMORY_GROUPS: frozenset[str] = frozenset({"core_memory", "user_profile", "agent_profile"})
    _CRED_PREFIX = "cred:"

    def __init__(self) -> None:
        self._agents: dict[str, AgentSession] = {}
        self._agents_lock = threading.Lock()
        # Per-session chat serialization.
        # Concurrent chat() calls for the SAME session race on shared agent state
        # and memory writes.  A per-session lock serializes them while leaving
        # DIFFERENT sessions fully concurrent.
        # _chat_locks is guarded by _agents_lock for creation/deletion.
        self._chat_locks: dict[str, threading.Lock] = {}
        self._session_lifecycle_tokens: dict[str, object] = {}
        # Set by _start_gateway_server so the first session boot resumes it.
        self._pending_resume_session_id: str | None = None
        # Authoring state: pending patches and revert snapshots, per instance.
        self._pending_proposals: dict[str, str] = {}
        self._revert_snapshots: dict[str, str] = {}
        self._authoring_lock = threading.Lock()

    def _boot_session_agent(
        self, session_id: str, resume_session_id: str | None = None
    ) -> AgentSession:
        """Boot a fresh agent, optionally resuming a prior session's message history.

        Args:
            session_id: The new gateway session being created.
            resume_session_id: If set, the prior SessionStore session whose transcript
                to replay into the new agent's memory before the first turn.

        Returns:
            A booted :class:`AgentSession` ready to receive user input.
        """
        agent = boot_agent(resume_session_id=resume_session_id)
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
            raise GatewayProtocolError("Unknown session_id")
        return agent

    def register_connection(
        self,
        session_id: str,
        _req: ConnectRequest,
        resume_session_id: str | None = None,
    ) -> None:
        """Boot and register an agent without racing active chats or closure."""
        with self._agents_lock:
            if resume_session_id is None:
                pending = self._pending_resume_session_id
                if pending and not self._agents:
                    self._pending_resume_session_id = None
                    resume_session_id = pending

            lifecycle_token = self._session_lifecycle_tokens.setdefault(session_id, object())
            previous_agent = self._agents.get(session_id)
            session_lock = self._chat_locks.setdefault(session_id, threading.Lock())

        agent = self._boot_session_agent(session_id, resume_session_id=resume_session_id)

        installed = False
        # Replacement must wait until the old agent has no active turn.
        with session_lock:
            with self._agents_lock:
                if (
                    self._session_lifecycle_tokens.get(session_id) is lifecycle_token
                    and self._agents.get(session_id) is previous_agent
                    and self._chat_locks.get(session_id) is session_lock
                ):
                    self._agents[session_id] = agent
                    installed = True

            if installed:
                if previous_agent is not None:
                    _shutdown_agent(previous_agent, session_id, "connection replacement")
            else:
                # The session was closed or another replacement won the race.
                _shutdown_agent(agent, session_id, "stale connection registration")

    def close_connection(self, session_id: str) -> None:
        """Remove a session and wait for its active turn before shutting it down."""
        with self._agents_lock:
            agent = self._agents.pop(session_id, None)
            session_lock = self._chat_locks.pop(session_id, None)
            self._session_lifecycle_tokens.pop(session_id, None)

        if agent is None:
            return

        if session_lock is None:
            _shutdown_agent(agent, session_id, "connection close")
            return

        # Do not hold _agents_lock while waiting. An active chat needs that
        # lock briefly to complete its post-acquisition session validation.
        with session_lock:
            agent.shutdown()

    def rehydrate_session(self, session_id: str) -> AgentSession | None:
        """Rehydrate a session without racing active chats or connection closure."""
        with self._agents_lock:
            lifecycle_token = self._session_lifecycle_tokens.setdefault(session_id, object())
            previous_agent = self._agents.get(session_id)
            session_lock = self._chat_locks.setdefault(session_id, threading.Lock())

        try:
            agent = self._boot_session_agent(session_id, resume_session_id=session_id)
        except Exception:  # noqa: BLE001 - boot failure must return None
            _logger.warning(
                "rehydrate_session: failed to boot agent for session %r",
                session_id,
                exc_info=True,
            )
            return None

        installed = False
        with session_lock:
            with self._agents_lock:
                if (
                    self._session_lifecycle_tokens.get(session_id) is lifecycle_token
                    and self._agents.get(session_id) is previous_agent
                    and self._chat_locks.get(session_id) is session_lock
                ):
                    self._agents[session_id] = agent
                    installed = True

            if installed:
                if previous_agent is not None:
                    _shutdown_agent(previous_agent, session_id, "rehydration replacement")
                return agent

            # Do not resurrect a closed session or overwrite a newer agent.
            _shutdown_agent(agent, session_id, "stale session rehydration")
            return None

    def _reload_agents(self) -> None:
        """Reboot cached agents without shutting down one used by an active turn."""
        with self._agents_lock:
            sessions = [
                (session_id, agent, self._chat_locks.get(session_id))
                for session_id, agent in self._agents.items()
            ]

        for session_id, old, session_lock in sessions:
            if session_lock is None:
                continue

            try:
                fresh = self._boot_session_agent(session_id)
            except Exception:  # noqa: BLE001 - one failed reload must not stop others
                _logger.warning(
                    "Failed to reload agent for session %r",
                    session_id,
                    exc_info=True,
                )
                continue

            replaced = False
            # Serialize replacement and retirement with chats for this session.
            with session_lock:
                with self._agents_lock:
                    if (
                        self._agents.get(session_id) is old
                        and self._chat_locks.get(session_id) is session_lock
                    ):
                        self._agents[session_id] = fresh
                        replaced = True

                if replaced:
                    _shutdown_agent(old, session_id, "agent reload replacement")
                else:
                    # The session was closed or replaced while the new agent
                    # was booting. Do not resurrect it; retire the unused agent.
                    _shutdown_agent(fresh, session_id, "stale agent reload")

    def chat(self, session_id: str, prompt: str) -> str:
        """Run a chat only while the same session remains registered."""
        with self._agents_lock:
            agent = self._agents.get(session_id)
            session_lock = self._chat_locks.get(session_id)

            if agent is None:
                raise GatewayProtocolError("Unknown session_id")
            if session_lock is None:
                raise GatewayProtocolError("Session lock unavailable")

        # Never hold _agents_lock while blocking on the per-session lock.
        with session_lock:
            # close_connection may have removed this session while this chat
            # was waiting. Do not execute against a stale or shutting-down agent.
            with self._agents_lock:
                if (
                    self._agents.get(session_id) is not agent
                    or self._chat_locks.get(session_id) is not session_lock
                ):
                    raise GatewayProtocolError("Unknown session_id")

            return agent.chat(prompt)

    def interrupt_session(self, session_id: str) -> dict[str, Any]:
        """Signal the live session's execution loop to stop at its next iteration.

        Sets the ``threading.Event`` inside ``ExecutionLoop`` so the loop exits
        cleanly at the top of the next iteration (after the current LLM chunk / tool call
        finishes).  Thread-safe; safe to call even when no turn is in progress.

        Args:
            session_id: The gateway session to interrupt.

        Returns:
            ``{"interrupted": True}`` when the signal was delivered;
            ``{"interrupted": False}`` when the session is not found.
        """
        with self._agents_lock:
            agent = self._agents.get(session_id)
        if agent is None:
            return {"interrupted": False}
        try:
            agent.loop.cancel()
            return {"interrupted": True}
        except Exception:  # noqa: BLE001 - cancellation failure maps to False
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
            )
            for snap in snapshots
        ]

    def session_state(self, session_id: str) -> dict[str, Any]:
        return asdict(self._get_agent(session_id).snapshot_session_state())

    def recent_sessions(self, limit: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            return [dict(item) for item in agent.query_recent_sessions(limit=limit)]
        # BB-13: no agent has booted yet (e.g. a fresh server start, before the
        # first message). Read persisted sessions straight from the SessionStore
        # so the conversation dropdown isn't empty on boot. The agent path and
        # this path both delegate to SessionStore.get_recent_sessions, so the
        # returned shape is identical. Returning [] here would hide every prior
        # conversation until a turn ran.
        store = SessionStore(db_path=str(get_hachi_paths().sessions_db))
        try:
            return [dict(item) for item in store.get_recent_sessions(limit=limit)]
        finally:
            store.shutdown()

    def session_messages(self, session_id: str, limit: int = 500) -> list[dict[str, Any]]:
        """Return the stored transcript for a session, live or past. Used by resume."""
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            return [dict(item) for item in agent.query_session_messages(session_id, limit=limit)]
        # BB-34: no agent booted yet (cold gateway start before the first turn).
        # Mirror the BB-13 fallback used by recent_sessions(): read directly from
        # the durable SessionStore so past-session histories load on the picker.
        store = SessionStore(db_path=str(get_hachi_paths().sessions_db))
        try:
            return [dict(item) for item in store.get_session_messages(session_id, limit=limit)]
        finally:
            store.shutdown()

    def delete_session_record(self, session_id: str) -> bool:
        """Permanently delete a persisted session from the store. True if it existed."""
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return False
        return bool(agent.delete_session(session_id))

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

    def mcp_inventory(self) -> dict[str, Any]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"server_count": 0, "total_tool_count": 0, "servers": []}
        return asdict(agent.snapshot_mcp_inventory())

    def active_jobs(self) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        return [asdict(job) for job in agent.snapshot_active_jobs()]

    def failed_jobs(self, limit: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        return [asdict(job) for job in agent.snapshot_failed_jobs(limit=limit)]

    def permission_audit(self, limit: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        return [asdict(item) for item in agent.snapshot_permission_audit(limit=limit)]

    def subagent_reports(self, query: str, top_k: int) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return []
        reports = agent.query_subagent_reports(query=query, top_k=top_k)
        return [asdict(item) for item in reports]

    def list_schedules(self) -> list[dict[str, Any]]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is not None:
            return agent.snapshot_schedules()
        # No active session: read from disk so GET /schedules works before
        # the user opens the chat (or after a gateway restart with no live session).
        return [s.to_dict() for s in ScheduleStore(get_hachi_paths().schedules_file).load()]

    def cancel_schedule(self, schedule_id: str) -> dict[str, Any]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"ok": False, "detail": "no active session"}
        ok = agent.cancel_schedule(schedule_id)
        return {"ok": ok, "schedule_id": schedule_id}

    def toggle_schedule(self, schedule_id: str, enabled: bool) -> dict[str, Any]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"ok": False, "detail": "no active session"}
        ok = agent.toggle_schedule_enabled(schedule_id, enabled=enabled)
        return {"ok": ok, "schedule_id": schedule_id, "enabled": enabled}

    def run_schedule_now(self, schedule_id: str) -> dict[str, Any]:
        with self._agents_lock:
            agent = next(iter(self._agents.values()), None)
        if agent is None:
            return {"ok": False, "detail": "no active session"}
        ok = agent.run_schedule_now(schedule_id)
        return {"ok": ok, "schedule_id": schedule_id}

    def shutdown(self) -> None:
        with self._agents_lock:
            agents = list(self._agents.values())
            self._agents.clear()
        for agent in agents:
            _shutdown_agent(agent, None, "runtime shutdown")
