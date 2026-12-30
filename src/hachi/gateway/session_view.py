"""What one caller sees of a session, under either of its ids.

A conversation has the id that its gateway session uses and the id it is saved under. Both
reach the live session when there is one, and the saved history when there is none
(BB-1439). A caller who may not use the conversation gets what an unknown id gets.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from hachi.core.events import EVENTS_PER_RUN
from hachi.gateway.saved_sessions import unknown_session

if TYPE_CHECKING:
    from hachi.core.sessions import SavedSession
    from hachi.gateway.control_plane import GatewayControlPlane
    from hachi.gateway.saved_sessions import SavedSessions

# A cursor below the first run's numbers counts the events of the saved history. The
# history holds at most 500 messages with at most two events each.
_WHOLE_HISTORY = 1_000


#: Whether a caller may see the session with this gateway id.
SessionFilter = Callable[[str], bool]


def _may_see(owner: str | None, caller_hash: str | None) -> bool:
    return None in (owner, caller_hash) or owner == caller_hash


def filter_for(plane: GatewayControlPlane, caller_hash: str | None) -> SessionFilter:
    """Return the check for which sessions a caller may see.

    Args:
        plane: The control plane.
        caller_hash: The digest of the caller's token, or None without authentication.
    """
    if caller_hash is not None:
        plane.refresh_session_owners()
    return lambda session_id: _may_see(plane.get_session_owner(session_id), caller_hash)


@dataclass(frozen=True, slots=True)
class SessionView:
    """One caller's view of the session that an id names.

    Attributes:
        plane: The control plane.
        session_id: The id from the request, either of the two.
        caller_hash: The digest of the caller's token, or None without authentication.
    """

    plane: GatewayControlPlane
    session_id: str
    caller_hash: str | None

    def target(self) -> str:
        """Return the id to ask the control plane about.

        That is the gateway id while the session is live and the saved id otherwise. An id
        that names nothing the caller may use comes back unchanged.
        """
        sessions = self.plane.saved_sessions
        if sessions is None or sessions.is_live(self.session_id):
            return self.session_id
        saved = sessions.find(self.session_id, self.caller_hash)
        if saved is None:
            return self.session_id
        return saved.gateway_id if sessions.is_live(saved.gateway_id) else saved.saved_id

    def gateway_id(self) -> str:
        """Return the id that the session's events are recorded under, now or once it resumes."""
        sessions = self.plane.saved_sessions
        if sessions is None or sessions.is_live(self.session_id):
            return self.session_id
        saved = sessions.find(self.session_id, self.caller_hash)
        return saved.gateway_id if saved else self.session_id

    def live_session(self) -> str | None:
        """Return the gateway id of the live session, or None if the caller may use none."""
        target = self.target()
        sessions = self.plane.saved_sessions
        if sessions is None:
            return target
        if not sessions.is_live(target):
            return None
        return target if self._owns(target) else None

    def may_read(self) -> bool:
        """Return whether the caller may read the session's messages."""
        return self._owns(self.target())

    def exists(self) -> bool:
        """Return whether the id names a session that the caller may know of."""
        sessions = self.plane.saved_sessions
        target = self.target()
        return sessions is None or sessions.is_live(target) or sessions.is_saved(target)

    def _owns(self, target: str) -> bool:
        return _may_see(self.plane.get_session_owner(target), self.caller_hash)

    def close(self) -> dict[str, Any]:
        """Close the session for good. Its saved id also deletes the history."""
        sessions = self.plane.saved_sessions
        if sessions is None or sessions.find(self.session_id, self.caller_hash) is None:
            return self.plane.close_session(self.session_id)
        return sessions.close(self.session_id)

    def transcript(self, limit: int) -> dict[str, Any] | None:
        """Return the saved messages, or None if there are none the caller may read."""
        sessions = self.plane.saved_sessions
        saved = sessions.find(self.session_id, self.caller_hash) if sessions else None
        saved_id = saved.saved_id if saved else self.session_id
        transcript = self.plane.session_transcript(session_id=saved_id, limit=limit)
        return transcript and {**transcript, "session_id": self.session_id}

    def read_events(self, after: int, limit: int) -> dict[str, Any]:
        """Return the events after a cursor, across restarts of the gateway.

        Each run of a session numbers its events above those of the runs before it, so a
        cursor from an earlier run gets everything from this one. A cursor below that
        counts the saved history, which comes first.

        Args:
            after: The last event number the caller has seen, or 0.
            limit: The most events to return.

        Raises:
            GatewayProtocolError: If the session is live and belongs to another caller. A
                stream can find that out late, when the owner resumes the session.
        """
        target = self.target()
        sessions = self.plane.saved_sessions
        if sessions is not None and sessions.is_live(target):
            if self.live_session() is None:
                raise unknown_session(self.session_id)
            if after < EVENTS_PER_RUN:
                saved = sessions.find(target, self.caller_hash)
                if saved is not None and self._starts_with_history(target, after):
                    return self._history_page(sessions, saved, after, limit)
        batch = self.plane.read_session_events(session_id=target, after=after, limit=limit)
        return {**batch, "session_id": self.session_id}

    def _starts_with_history(self, gateway_id: str, after: int) -> bool:
        """Return whether a low cursor needs the saved history before the live events.

        The live events are complete for a client that opened the session in this run, so
        its first read keeps getting them.
        """
        first = self.plane.read_session_events(session_id=gateway_id, after=0, limit=1)["events"]
        if not first:
            return False
        is_complete = first[0]["sequence"] == EVENTS_PER_RUN + 1
        return after > 0 or self.session_id != gateway_id or not is_complete

    def _history_page(
        self, sessions: SavedSessions, saved: SavedSession, after: int, limit: int
    ) -> dict[str, Any]:
        history = self.plane._synthesize_history_events(saved.saved_id, 0, _WHOLE_HISTORY)
        if after > len(history):  # A cursor from before events were numbered by run.
            batch = self.plane.read_session_events(
                session_id=saved.gateway_id, after=after, limit=limit
            )
            return {**batch, "session_id": self.session_id}
        events = history[after : after + limit]
        if len(events) < limit:
            running = sessions.unsaved_turn_events(saved.gateway_id)
            events += [asdict(event) for event in running[: limit - len(events)]]
        return {
            "session_id": self.session_id,
            "events": events,
            "next_sequence": events[-1]["sequence"] if events else after,
        }
