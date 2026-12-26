"""Send what happens to a background job to the chat that the job works for."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

Report = Callable[[str, dict[str, Any]], None]


class JobEvents:
    """The open chats of this process, with the function that takes the events of each one.

    The workers of all chats take their jobs from one queue, so a worker often runs a job of
    another chat.
    """

    def __init__(self) -> None:
        self._chats: dict[str, Report] = {}
        self._lock = threading.Lock()

    def listen(self, session_id: str, report: Report) -> Callable[[], None]:
        """Let a chat get the events of its jobs.

        Args:
            session_id: The chat, by its id in the session store.
            report: Takes the name of an event and its payload.

        Returns:
            Ends it, unless another agent that carries on the chat has taken over.
        """
        with self._lock:
            self._chats[session_id] = report

        def stop() -> None:
            with self._lock:
                if self._chats.get(session_id) is report:
                    del self._chats[session_id]

        return stop

    def find(self, session_id: str) -> Report | None:
        """Return the function that takes the events of a chat, or None if it isn't open here."""
        with self._lock:
            return self._chats.get(session_id)
