"""Starts the MCP servers of a new session."""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ServerStart:
    """A server to start, and the function that starts it and says whether that worked."""

    name: str
    run: Callable[[], bool]


def start_side_by_side(starts: Sequence[ServerStart]) -> Iterator[tuple[str, bool]]:
    """Start every server at once, so that a slow one doesn't hold up the others.

    The servers start when you ask for the first result.

    Args:
        starts: The servers to start.

    Yields:
        Each server's name and whether it started, as soon as that is known.
    """
    ended: queue.SimpleQueue[tuple[str, bool]] = queue.SimpleQueue()

    def _start(server: ServerStart) -> None:
        started = False
        try:
            started = server.run()
        except Exception:  # noqa: BLE001 - the session starts without this server
            logger.warning("MCP server %r failed to start", server.name, exc_info=True)
        finally:
            ended.put((server.name, started))

    # Daemon threads, so that Ctrl+C ends Hachi while a server is still silent.
    threads = [
        threading.Thread(target=_start, args=(s,), name=f"mcp-start-{s.name}", daemon=True)
        for s in starts
    ]
    for thread in threads:
        thread.start()
    for _ in threads:
        yield ended.get()
    for thread in threads:
        thread.join()
