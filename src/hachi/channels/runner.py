"""A SessionRunner backed by real in-process agent sessions.

Maps each channel session key to its own persistent :class:`AgentSession` so a
user's conversation keeps context across messages. Kept out of
:mod:`hachi.channels.base` so the routing core stays free of the heavy,
credentialed agent runtime.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.gateway.shared_services import ProcessSharedServices

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


class GatewaySessionRunner:
    """Lazily boot one AgentSession per session key and run turns on it.

    Turns of different sessions may run at the same time, each on its own thread. The
    caller runs the turns of one session one after another.
    """

    def __init__(self, boot: Callable[[], AgentSession] = boot_agent) -> None:
        self._boot = boot
        self._agents: dict[str, AgentSession] = {}
        self._lock = threading.Lock()
        self._is_stopping = False

    def _agent_for(self, session_key: str) -> AgentSession:
        with self._lock:
            agent = self._agents.get(session_key)
        if agent is None:
            # Outside the lock: a boot can wait for a slow MCP server.
            agent = self._boot()
            agent.surface = "channel"  # Anyone may be writing, not only the user (BB-392).
            with self._lock:
                self._agents[session_key] = agent
                is_stopping = self._is_stopping
            if is_stopping:
                agent.end_turns()
        return agent

    def __call__(self, session_key: str, text: str) -> str:
        return self._agent_for(session_key).chat(text)

    def interrupt(self) -> None:
        """Stop the running turns and any later one, because the program is about to end.

        Most of them end within about a second. An agent that is still starting gets the stop
        as soon as it has started, so its first turn asks the model nothing (BB-587).
        """
        with self._lock:
            self._is_stopping = True
            agents = list(self._agents.values())
        for agent in agents:
            agent.end_turns()

    def shutdown(self) -> None:
        """Save and close every session and what they share. Call :meth:`interrupt` first."""
        with self._lock:
            agents = list(self._agents.values())
            self._agents.clear()
        for agent in agents:
            try:
                agent.shutdown()
            except Exception:
                # One agent failing to shut down must not stop the others.
                logger.exception("A channel agent session failed to shut down")
        ProcessSharedServices.shutdown_all()
