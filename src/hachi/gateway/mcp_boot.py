"""Starts the MCP servers that the chats of this process share."""

from __future__ import annotations

import hashlib
import logging
import queue
import threading
import time
from dataclasses import astuple, dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from hachi.core.security import KeyStoreError, create_default_secret_store

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator, Sequence

    from hachi.core.mcp import MCPManager, MCPServerConfig
    from hachi.og_engine.parser import OGNode

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ServerStart:
    """A server to start.

    Attributes:
        name: The server's name.
        run: Starts it, and says whether that worked.
        definition: What it is started from, as a digest, because that can hold a password.
    """

    name: str
    run: Callable[[], bool]
    definition: str = ""


def node_start(manager: MCPManager, node: OGNode) -> ServerStart:
    """Return how to start the server that a skill file declares."""
    config = sorted((node.config or {}).items())
    return ServerStart(node.name, partial(manager.setup_from_node, node), _digest(config))


def config_start(manager: MCPManager, cfg: MCPServerConfig) -> ServerStart:
    """Return how to start the server that the settings name."""
    values = [*cfg.env.values(), *cfg.headers.values()]
    names = [value.removeprefix("secret:") for value in values if value.startswith("secret:")]
    definition = _digest([astuple(cfg), [_read_secret(name) for name in names]])
    return ServerStart(cfg.name, partial(manager.setup_from_config, cfg), definition)


def find_disabled(config: dict[str, Any]) -> set[str]:
    """Return the names of the servers that a person turned off in the settings."""
    entries = config.get("mcp_servers")
    if not isinstance(entries, dict):
        return set()
    return {
        str(name)
        for name, entry in entries.items()
        if isinstance(entry, dict) and not entry.get("enabled", True)
    }


def _read_secret(name: str) -> str | None:
    try:
        return create_default_secret_store().get(f"cred:{name}")
    except KeyStoreError:  # The server says so itself when it starts.
        return None


def _digest(parts: list[Any]) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


class ServerPool:
    """The servers that all chats of this process share (BB-363), as the settings want them.

    Each chat that starts brings them up to date: a server that didn't change keeps running,
    and one that the settings no longer name stops. So no chat gets a server with the folders
    or the password that it had when the first chat started.
    """

    def __init__(self, manager: MCPManager) -> None:
        """Keep the servers of *manager* up to date. It starts none yet."""
        self._manager = manager
        self._lock = threading.RLock()
        self._definitions: dict[str, str] = {}
        self._failures: dict[str, tuple[str, float]] = {}  # The definition, and the time.
        self._disabled: Collection[str] = ()
        self._asked_at = 0.0

    def configure(
        self, run: Callable[[MCPManager], None], disabled: Collection[str] = ()
    ) -> MCPManager:
        """Let *run* bring the servers up to date for a chat, one chat at a time.

        Args:
            run: Calls :meth:`bring_up`.
            disabled: The servers that a person turned off. They keep running, because the
                open chats that have them can turn them on again.
        """
        asked_at = time.monotonic()
        with self._lock:
            self._asked_at, self._disabled = asked_at, disabled
            run(self._manager)
        return self._manager

    def bring_up(self, starts: Sequence[ServerStart]) -> Iterator[tuple[str, bool]]:
        """Start those servers that don't run yet, and stop those that aren't in *starts*.

        Yields:
            Each server's name and whether it runs, as soon as that is known.
        """
        wanted = {start.name: start.definition for start in starts}
        for name in set(self._manager._servers).difference(wanted, self._disabled):
            self._manager.remove_server(name)
        due: list[ServerStart] = []
        for start in starts:
            if self._runs(start) or self._has_failed_since(self._asked_at, start):
                yield start.name, self._runs(start)
            else:
                self._stop(start.name)
                due.append(start)
        for name, started in start_side_by_side(due):
            self._note(name, wanted[name], started=started)
            yield name, started

    def start(self, cfg: MCPServerConfig) -> bool:
        """Start a server that a person added, unless another chat has just done it.

        Returns:
            Whether the server runs.
        """
        asked_at = time.monotonic()
        start = config_start(self._manager, cfg)
        with self._lock:
            if self._runs(start) or self._has_failed_since(asked_at, start):
                return self._runs(start)
            self._stop(cfg.name)
            started = False
            try:
                started = start.run()
            finally:
                self._note(cfg.name, start.definition, started=started)
        return started

    def _runs(self, start: ServerStart) -> bool:
        server = self._manager._servers.get(start.name)
        is_same = self._definitions.get(start.name) == start.definition
        return server is not None and is_same and server.is_alive

    def _has_failed_since(self, asked_at: float, start: ServerStart) -> bool:
        """Whether the server failed for another chat while this one waited for its turn."""
        definition, failed_at = self._failures.get(start.name, ("", 0.0))
        return definition == start.definition and failed_at > asked_at

    def _note(self, name: str, definition: str, *, started: bool) -> None:
        self._definitions[name] = definition
        self._failures.pop(name, None)
        if not started:
            self._failures[name] = (definition, time.monotonic())

    def _stop(self, name: str) -> None:
        """End a connection that a new one replaces. The chats that have its tools follow."""
        server = self._manager._servers.pop(name, None)
        if server is not None:
            try:
                server.stop()
            except Exception:  # noqa: BLE001 - the new one can start all the same
                logger.warning("MCP server %r didn't stop cleanly", name, exc_info=True)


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
