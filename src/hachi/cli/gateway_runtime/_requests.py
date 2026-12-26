"""Give each request of the OpenAI-compatible API an agent of its own, for one turn.

The client sends its whole conversation with every request, so nothing of a request is kept:
its agent starts from the client's messages, and its row in the session store, which holds
only its cost, is deleted with it. The daily spending keeps the cost.

These agents stay apart from the agents of the live sessions. The rest of the runtime picks
any live agent to answer for the gateway, reboots every one after a settings change, and lets
the first one carry on the conversation of ``--resume``. None of that fits an agent that is
gone a moment later, and whose conversation is another program's.
"""

from __future__ import annotations

import gc
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from hachi.cli.gateway_runtime._base import _shutdown_agent
from hachi.cli.gateway_runtime._ownership import _OwnershipMixin
from hachi.cli.gateway_runtime._resume import _ResumeMixin
from hachi.gateway._turn_log import REQUEST_SURFACE
from hachi.gateway.control_plane import GatewayProtocolError
from hachi.gateway.orchestrator import LAST_TURN_SECONDS, boot_agent
from hachi.gateway.turns import TurnRequest

if TYPE_CHECKING:
    from hachi.gateway.control_plane import ConnectRequest
    from hachi.gateway.orchestrator import AgentSession

# How many ended agents may wait for the garbage collector. Each holds about 10 MB and two
# open files.
_MAX_ENDED_AGENTS = 10


@dataclass(frozen=True, slots=True)
class _Request:
    """The agent of one request, and the lock that its turn holds."""

    agent: AgentSession
    turn: threading.Lock = field(default_factory=threading.Lock)


class _RequestsMixin(_OwnershipMixin, _ResumeMixin):
    """Runs the agents of the requests that keep no conversation."""

    def __init__(self, on_event: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        super().__init__(on_event)
        # All are guarded by _agents_lock.
        self._requests: dict[str, _Request] = {}
        self._ended_requests: dict[str, str] = {}  # The saved ids of rows to delete.
        self._ended_agents = 0  # Since the last garbage collection.

    def register_connection(
        self, session_id: str, req: ConnectRequest, resume_session_id: str | None = None
    ) -> None:
        """Boot an agent, which starts from the client's messages if this is a request."""
        if not req or req.surface != REQUEST_SURFACE:
            super().register_connection(session_id, req, resume_session_id)
            return
        self.gate.check()
        agent = boot_agent(on_event=self._on_event, session_id=session_id)
        agent.surface = req.surface
        agent.memory.hold_conversation(list(req.history))
        with self._agents_lock:
            is_stopping = self.gate.is_closed
            if not is_stopping:
                self._requests[session_id] = _Request(agent)
        if is_stopping:
            self._end_request(session_id, agent)
            self.gate.check()

    def set_session_owner(self, session_id: str, owner_token_hash: str) -> str | None:
        """Save whose session this is, also for the agent of a request."""
        request = self._find_request(session_id)
        if request is None:
            return super().set_session_owner(session_id, owner_token_hash)
        request.agent.set_session_owner(owner_token_hash)
        return None  # Nobody learns the saved id, so the owner cache doesn't need it.

    def chat(self, session_id: str, prompt: str, *, turn: TurnRequest | None = None) -> str:
        """Send *prompt* to the session's agent and return the reply.

        *turn* passes through to the agent.

        Raises:
            GatewayUnavailableError: If Hachi is stopping. Nothing was started or saved.
        """
        with self.gate.message():
            request = self._find_request(session_id)
            if request is None:
                return super().chat(session_id, prompt, turn=turn)
            with request.turn:
                if self._find_request(session_id) is None:
                    raise GatewayProtocolError("Unknown session_id")
                return request.agent.chat(prompt, turn=turn)

    def interrupt_session(self, session_id: str) -> dict[str, Any]:
        """Stop the session's turn within about a second."""
        request = self._find_request(session_id)
        if request is None:
            return super().interrupt_session(session_id)
        request.agent.loop.cancel()
        return {"interrupted": True}

    def close_connection(self, session_id: str) -> None:
        """Stop the session's agent. That of a request stops when its turn has ended."""
        with self._agents_lock:
            request = self._requests.pop(session_id, None)
        if request is None:
            super().close_connection(session_id)
            return
        request.agent.loop.cancel()
        with request.turn:
            _shutdown_agent(request.agent, session_id, "the end of a request")
        with self._agents_lock:
            if request.agent._session_id:
                self._ended_requests[session_id] = request.agent._session_id
        self._free_ended_agents(1)

    def _shut_down_idle_agents(self, session_lock: threading.Lock) -> int:
        """Shut down the retired agents of a session, and return how many there were."""
        count = super()._shut_down_idle_agents(session_lock)
        self._free_ended_agents(count)
        return count

    def _free_ended_agents(self, count: int) -> None:
        """Run the garbage collector if enough agents have ended since it last ran.

        The parts of an agent refer to each other, so only the collector frees them. It counts
        Python objects, and would let many agents pile up: most of what they hold is TLS
        certificates and database handles, which it doesn't see.

        Args:
            count: How many agents have ended now.
        """
        with self._agents_lock:
            self._ended_agents += count
            is_time_to_collect = self._ended_agents >= _MAX_ENDED_AGENTS
            if is_time_to_collect:
                self._ended_agents = 0
        if is_time_to_collect:
            gc.collect()

    def delete_session_record(self, session_id: str) -> bool:
        """Delete a saved session, or the row of a request that has ended.

        Args:
            session_id: A session's saved id, or a request's gateway id.

        Returns:
            Whether there was one.
        """
        with self._agents_lock:
            saved_id = self._ended_requests.pop(session_id, session_id)
        return super().delete_session_record(saved_id)

    def shutdown(self) -> None:
        """Stop every agent, and delete the rows of the requests."""
        self.begin_shutdown()
        self.gate.wait_until_empty(LAST_TURN_SECONDS)
        with self._agents_lock:
            requests = dict(self._requests)
            self._requests.clear()
        for session_id, request in requests.items():
            self._end_request(session_id, request.agent)
        super().shutdown()

    def begin_shutdown(self) -> None:
        """Take nothing new, and stop every turn, also those of the requests."""
        super().begin_shutdown()
        with self._agents_lock:
            requests = list(self._requests.values())
        for request in requests:
            request.agent.end_turns()

    def _end_request(self, session_id: str, agent: AgentSession) -> None:
        """Shut down a request's agent, and delete its row, for a gateway that stops."""
        _shutdown_agent(agent, session_id, "runtime shutdown")
        if agent._session_id:
            super().delete_session_record(agent._session_id)

    def _get_agent(self, session_id: str) -> AgentSession:
        request = self._find_request(session_id)
        return super()._get_agent(session_id) if request is None else request.agent

    def _find_request(self, session_id: str) -> _Request | None:
        with self._agents_lock:
            return self._requests.get(session_id)
