"""Starts the MCP servers of a new session."""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Sequence

    from hachi.core.mcp import MCPManager

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ServerStart:
    """A server to start, and the function that starts it and says whether that worked.

    Attributes:
        name: The server's name.
        run: Starts it, and says whether that worked.
        definition: What it starts from, as text, so a changed server starts anew.
    """

    name: str
    run: Callable[[], bool]
    definition: str = ""


def reconcile_mcp_servers(
    manager: MCPManager,
    starts: Sequence[ServerStart],
    definitions: dict[str, str],
    disabled: Collection[str] = (),
) -> tuple[list[ServerStart], list[str]]:
    """Return which starts must run, and which servers already run unchanged.

    Servers that are no longer wanted stop unless they are disabled. A server whose
    definition changed stops before its new start.

    Args:
        manager: The shared MCP manager.
        starts: The servers the current settings want.
        definitions: The definition of each server that the manager started.
        disabled: The names of servers a person turned off.

    Returns:
        The starts that must run, and the names of the servers that already run.
    """
    servers = manager._servers
    wanted = {start.name: start.definition for start in starts}
    for name in list(servers):
        if name not in wanted and name not in disabled:
            manager.remove_server(name)
            definitions.pop(name, None)
    due: list[ServerStart] = []
    running: list[str] = []
    for start in starts:
        server = servers.get(start.name)
        if (
            server is not None
            and server.is_alive
            and definitions.get(start.name) == start.definition
        ):
            running.append(start.name)
            continue
        if server is not None:
            manager.remove_server(start.name)
        definitions[start.name] = start.definition
        due.append(start)
    return due, running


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
