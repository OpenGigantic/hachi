"""Process-level service singletons shared by every gateway session.

Rationale:
  The MCP subprocess servers, the memory provider, and the full .og skill index
  are read-mostly and fully shareable. Booting them per session would mean up
  to 100 MCP server sets per process at the 100-session cap.

Shared across all sessions (one per process):
  - SkillEngine: indexes all .og files; read-mostly, thread-safe counters.
  - MCPManager: manages MCP subprocess servers; sessions share the pool.
  - The memory provider over the memory/*.og files, with its embedding model.
  - MemoryIndex: FTS5 index over memory/*.og files.
  - RoutingConfigStore: the newest saved routing, the same one for every config.

Per-session only:
  - ExecutionLoop, MemoryManager, ConversationMemory, CostTracker, session state.

Usage::

    shared = ProcessSharedServices.get_or_create(config, brain_dir)
    # re-call with same config → returns the same instance (no re-init)
    same  = ProcessSharedServices.get_or_create(config, brain_dir)
    assert shared is same

    # A caller requesting a *different* memory backend gets its own instance,
    # keyed by a (brain_dir, memory_backend, memory_graph) fingerprint.
    other = ProcessSharedServices.get_or_create(alt_config, brain_dir)
    assert other is not shared
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from hachi.gateway.routing_store import RoutingConfigStore

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from pathlib import Path

    from hachi.core.config import MemorySettings
    from hachi.core.mcp import MCPManager
    from hachi.core.memory import MemoryIndex, MemoryProvider, MemoryWriter
    from hachi.core.runtime.store import RunStateStore
    from hachi.core.sessions import SessionStore
    from hachi.gateway.control_plane import GatewayControlPlane
    from hachi.jobs.queue import JobQueue


class _ScheduleRunnerLike(Protocol):
    """Minimal contract for a process-shared ScheduleRunner."""

    def start(self) -> None: ...
    def stop(self) -> None: ...


logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
# Keyed by config fingerprint so distinct configs get distinct instances.
_INSTANCES: dict[str, ProcessSharedServices] = {}


def identify_file(path: Path) -> tuple[int, int] | None:
    """Return what tells a file from another one with the same path, or None if there is none."""
    try:
        found = path.stat()
    except FileNotFoundError:
        return None
    return found.st_dev, found.st_ino


def _config_fingerprint(config: dict[str, Any], brain_dir: str) -> str:
    """Return a stable cache key for a (config, brain_dir) pair.

    Only the fields that affect *shared* service construction are included:
    ``memory.backend`` and ``brain_dir``.  All other
    per-session config keys are irrelevant to the singleton.
    """
    from hachi.core.config import MemorySettings

    memory = config.get("memory", {}) if isinstance(config.get("memory"), dict) else {}
    # The backend a config gets, so a config that names the default matches one that
    # leaves it out, and one that names another backend doesn't.
    backend = MemorySettings.model_validate(memory).backend
    raw = f"{brain_dir}|{backend}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _wire_memory_files(
    provider: MemoryProvider, graph_index: MemoryIndex | None, memory_writer: MemoryWriter | None
) -> MemoryProvider | None:
    """Give a provider that reads the memory files the shared index and writer.

    Returns:
        The provider sessions share, or None when they don't share one.
    """
    if graph_index is None or memory_writer is None:
        return None
    if not provider.reads_memory_files:
        return None
    provider.attach_memory_files(graph_index, memory_writer)
    return provider


@dataclass
class ProcessSharedServices:
    """Container for process-level singleton services.

    Obtain via ``ProcessSharedServices.get_or_create()``; never construct
    directly, to avoid bypassing the singleton guard.

    Instances are keyed by a fingerprint derived from ``brain_dir`` and the
    memory-backend fields of ``config``.  A caller that requests a different
    memory backend always gets a distinct instance, so it is never silently
    handed the wrong backend.

    Optional process-level services:
        event_bus:     Optional :class:`~hachi.core.events.EventBus`.  Set by
                       ``boot_agent`` when ``[events] bus_funnel=true``; used by
                       ``resume.py._get_process_bus()`` and the observability sink.
        wait_registry: Optional :class:`~hachi.core.runtime.waits.WaitConditionRegistry`.
                       Set by ``boot_agent`` when ``[jobs] durable_handlers=true``
                       so the scheduler sweep and wake endpoint share one registry.
        event_wait_bridge: The process bridge that wakes runs waiting for events.
    """

    skill_engine: Any  # SkillEngine
    mcp_manager: Any  # MCPManager
    graph_index: Any  # MemoryIndex | None
    memory_writer: Any  # MemoryWriter | None
    brain_dir: str
    # What each shared MCP server started from, so a new chat restarts a changed one.
    mcp_definitions: dict[str, str] = field(default_factory=dict, repr=False)
    # The provider over the memory files, which every session shares; None for
    # in_memory, which they don't.
    memory_provider: Any = field(default=None)  # FTS5MemoryProvider | None
    _fingerprint: str = field(default="", repr=False)
    initialized_at: float = field(default_factory=time.monotonic)
    # Process-level EventBus (None when bus_funnel flag is off).
    event_bus: Any = field(default=None)  # EventBus | None
    # Tracks single-instance background daemon threads claimed for this process.
    _background_tasks: set[str] = field(default_factory=set, repr=False)
    _background_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def claim_background_task(self, name: str) -> bool:
        """Atomically claim a named process-level background task once."""
        with self._background_lock:
            if name in self._background_tasks:
                return False
            self._background_tasks.add(name)
            return True

    # Process-level WaitConditionRegistry (None when durable_handlers off).
    wait_registry: Any = field(default=None)  # WaitConditionRegistry | None
    # Process-level EventWaitBridge (None until an event bus is active).
    event_wait_bridge: Any = field(default=None)  # EventWaitBridge | None
    # Set by get_or_create. Every instance has the same one, so a save reaches each session.
    routing_store: RoutingConfigStore | None = field(default=None)
    # ProviderRegistry published at boot and on live search reload, so the
    # search-fallback status reflects the active registry (BB-233).
    provider_registry: Any = field(default=None)  # ProviderRegistry | None
    # The sessions' tools share one Scheduler. ScheduleService has its own over the same
    # file, and is the only one that runs what is due.
    scheduler: Any = field(default=None)  # Scheduler | None
    scheduler_runner_started: bool = field(default=False)
    _schedule_runner_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _schedule_runners: list[_ScheduleRunnerLike] = field(default_factory=list, repr=False)
    _active_schedule_runner: _ScheduleRunnerLike | None = field(default=None, repr=False)

    def register_schedule_runner(self, runner: _ScheduleRunnerLike) -> bool:
        """Register *runner* and start it immediately if no active runner exists."""
        with self._schedule_runner_lock:
            if runner not in self._schedule_runners:
                self._schedule_runners.append(runner)
            if self._active_schedule_runner is None and not self.scheduler_runner_started:
                runner.start()
                self._active_schedule_runner = runner
                self.scheduler_runner_started = True
                return True
            return False

    def release_schedule_runner(self, runner: _ScheduleRunnerLike) -> _ScheduleRunnerLike | None:
        """Unregister a stopped *runner* and promote a live waiting sibling if one exists."""
        with self._schedule_runner_lock:
            if runner in self._schedule_runners:
                self._schedule_runners.remove(runner)
            if self._active_schedule_runner is not runner:
                return self._active_schedule_runner
            self._active_schedule_runner = None
            self.scheduler_runner_started = False
            while self._schedule_runners:
                candidate = self._schedule_runners[0]
                stop_event = getattr(candidate, "_stop", None)
                if stop_event is not None and stop_event.is_set():
                    self._schedule_runners.pop(0)
                    continue
                candidate.start()
                self._active_schedule_runner = candidate
                self.scheduler_runner_started = True
                return candidate
            return None

    # Process-level durable JobQueue shared with GatewayControlPlane for /runs/{id}/wake (ADR-0004).
    job_queue: JobQueue | None = field(default=None)
    # Process-level SessionStore shared across sessions and gateway routes (BB-363).
    session_store: SessionStore | None = field(default=None)
    _store_file: tuple[int, int] | None = field(default=None, repr=False)
    _replaced_stores: list[SessionStore] = field(default_factory=list, repr=False)
    _mcp_configured: bool = field(default=False, repr=False)
    _mcp_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _store_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _queue_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def ensure_mcp_configured(self, configure_fn: Callable[[MCPManager], None]) -> MCPManager:
        """Bring the shared ``MCPManager`` up to date with the settings (BB-363)."""
        with self._mcp_lock:
            configure_fn(self.mcp_manager)
            self._mcp_configured = True
        mgr: MCPManager = self.mcp_manager
        return mgr

    def ensure_session_store(self) -> SessionStore:
        """Return the process-wide ``SessionStore``, creating it lazily once (BB-363).

        A database that `hachi restore` puts in place of the former one gets a new store. The
        chats that write to the former one keep theirs (BB-733).
        """
        from hachi.core.config import get_hachi_paths

        with self._store_lock:
            path = get_hachi_paths().sessions_db
            if self.session_store is not None and self._store_file not in (
                None,
                identify_file(path),
            ):
                self._replaced_stores.append(self.session_store)
                self.session_store = None
            if self.session_store is None:
                from hachi.core.sessions import SessionStore

                self.session_store = SessionStore()
                self._store_file = identify_file(path)
            return self.session_store

    def attach_session(self, session: object) -> None:
        """Mark *session* as borrowing process-shared MCP, SessionStore, and JobQueue."""
        session._owns_mcp_manager = False  # type: ignore[attr-defined]
        session._owns_session_store = False  # type: ignore[attr-defined]
        session._owns_job_queue = False  # type: ignore[attr-defined]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @classmethod
    def instance(cls) -> ProcessSharedServices | None:
        """Return the most-recently-created singleton, or ``None`` if none exists yet.

        Used by ``resume.py`` and other internal callers that need the process bus
        or wait registry without knowing which config fingerprint was used at boot.
        Returns the *first* (usually only) cached instance; multi-config processes
        are single-user/single-boot, so this is the correct one.
        """
        with _LOCK:
            if not _INSTANCES:
                return None
            # Return the most recently created instance (last insertion in dict order,
            # Python 3.7+ guaranteed).
            return next(reversed(_INSTANCES.values()))

    @classmethod
    def routing_version(cls) -> int:
        """Return the version of the newest routing that a save published, or 0."""
        shared = cls.instance()
        store = getattr(shared, "routing_store", None)
        return store.version if store is not None else 0

    @classmethod
    def get_or_create(
        cls,
        config: dict[str, Any],
        brain_dir: str,
        *,
        force_reinit: bool = False,
    ) -> ProcessSharedServices:
        """Return the singleton for this (config, brain_dir) combination.

        Config fingerprint check:
          Instances are keyed by a fingerprint of ``(brain_dir, memory.backend)``.
          A caller requesting a different memory backend gets a
          distinct instance; it never silently inherits the first session's client.

        MCP health check:
          Before returning a cached instance the MCP manager is health-checked.
          If any server in the pool is dead the entire instance is torn down and
          re-initialized so sessions never inherit a broken pool.

        Args:
            config:       Full agent config dict (used for memory-backend selection).
            brain_dir:    Base data directory (platformdirs).
            force_reinit: If True, destroy the cached instance for this fingerprint
                          and create a fresh one.  Pass this in tests that need a
                          clean slate.
        """
        global _INSTANCES
        fp = _config_fingerprint(config, brain_dir)

        # Fast-path: check without the lock first (double-checked locking).
        if not force_reinit:
            existing = _INSTANCES.get(fp)
            if existing is not None:
                # Health-check before handing back a cached instance.
                if cls._mcp_pool_healthy(existing.mcp_manager):
                    return existing
                else:
                    logger.warning(
                        "ProcessSharedServices[%s]: MCP pool is unhealthy; "
                        "tearing down and re-initializing.",
                        fp,
                    )
                    force_reinit = True

        with _LOCK:
            # Re-check under the lock to avoid double-init races.
            if not force_reinit:
                existing = _INSTANCES.get(fp)
                if existing is not None:
                    if cls._mcp_pool_healthy(existing.mcp_manager):
                        return existing
                    logger.warning(
                        "ProcessSharedServices[%s]: MCP pool unhealthy under lock; "
                        "re-initializing.",
                        fp,
                    )

            new_instance = cls._init(config, brain_dir, fingerprint=fp)
            former = next(reversed(_INSTANCES.values()), None)
            new_instance.routing_store = former.routing_store if former else RoutingConfigStore()
            _INSTANCES[fp] = new_instance

        return new_instance

    @classmethod
    def _mcp_pool_healthy(cls, mcp_manager: Any) -> bool:
        """Return True if the MCP manager has no dead server connections.

        A dead pool is detected when at least one previously-started server is
        no longer alive.  An empty pool (no servers configured) is considered
        healthy because there is nothing to revive.
        """
        try:
            servers: dict[str, Any] = mcp_manager._servers
        except AttributeError:
            return True  # unknown manager type: assume healthy

        for server in servers.values():
            try:
                if not server.is_alive:
                    return False
            except Exception:
                return False  # unexpected error → treat as dead
        return True

    @classmethod
    def clear(cls) -> None:
        """Destroy all cached singletons (for testing only)."""
        global _INSTANCES
        with _LOCK:
            _shutdown_shared_queues(_INSTANCES.values())
            _INSTANCES.clear()

    @classmethod
    def clear_fingerprint(cls, config: dict[str, Any], brain_dir: str) -> None:
        """Destroy the singleton for a specific (config, brain_dir) pair (for testing only)."""
        global _INSTANCES
        fp = _config_fingerprint(config, brain_dir)
        with _LOCK:
            removed = _INSTANCES.pop(fp, None)
            if removed is not None:
                _shutdown_shared_queues([removed])

    @classmethod
    def shutdown_all(cls) -> None:
        """Clear every cached singleton, as the test suite does when it ends."""
        global _INSTANCES
        with _LOCK:
            _shutdown_shared_queues(_INSTANCES.values())
            _INSTANCES.clear()

    def ensure_job_queue(self) -> JobQueue:
        """Return the process-level durable JobQueue, creating it lazily once."""
        with self._queue_lock:
            if self.job_queue is None:
                from hachi.jobs.queue import SQLiteJobQueue

                self.job_queue = SQLiteJobQueue()
            return self.job_queue

    def bind_job_queue(self, queue: JobQueue) -> None:
        """Register *queue* as the shared queue if none is bound yet."""
        if self.job_queue is None:
            self.job_queue = queue

    def uptime_seconds(self) -> float:
        """How long (seconds) since this singleton was first created."""
        return time.monotonic() - self.initialized_at

    # ------------------------------------------------------------------
    # Private initialization
    # ------------------------------------------------------------------

    @classmethod
    def _init(
        cls, config: dict[str, Any], brain_dir: str, *, fingerprint: str = ""
    ) -> ProcessSharedServices:
        """One-time creation of all shared services."""
        from hachi.core.config import MemorySettings, get_hachi_paths
        from hachi.core.mcp import MCPManager
        from hachi.core.memory import resolve_provider
        from hachi.gateway.skill_library import load_skill_library

        paths = get_hachi_paths()

        # --- SkillEngine (shared read-mostly index) ---
        skill_engine = load_skill_library(paths.skills_dir)

        # --- MCPManager (shared MCP subprocess pool) ---
        mcp_manager = MCPManager()

        # --- The memory provider (shared by every session) ---
        _raw_memory = config.get("memory", {})
        _memory_settings = MemorySettings.model_validate(_raw_memory)
        _provider = resolve_provider(_memory_settings)
        _provider.initialize(brain_dir=brain_dir)

        # --- MemoryIndex / MemoryWriter over the memory files ---
        graph_index: Any = None
        memory_writer: Any = None
        # The keyword-only and sqlite backends search the memory files, so they need it.
        if _provider.reads_memory_files:
            try:
                from hachi.core.memory import MemoryIndex, MemoryWriter

                graph_index = MemoryIndex(
                    memory_dir=paths.memory_dir,
                    db_path=paths.memory_index_db,
                )
                graph_index.refresh()
                memory_writer = MemoryWriter(
                    memory_dir=paths.memory_dir,
                    graph_index=graph_index,
                )
                logger.info(
                    "ProcessSharedServices: MemoryIndex %d nodes; MemoryWriter ready",
                    graph_index.node_count,
                )
            except Exception:
                logger.debug("ProcessSharedServices: graph index init failed", exc_info=True)

        logger.info(
            "ProcessSharedServices[%s]: initialized (skills=%d, mcp=%s, graph=%s)",
            fingerprint or "default",
            len(skill_engine.get_all_nodes()),
            "ok",
            "ok" if graph_index else "none",
        )

        return cls(
            skill_engine=skill_engine,
            mcp_manager=mcp_manager,
            graph_index=graph_index,
            memory_writer=memory_writer,
            brain_dir=brain_dir,
            memory_provider=_wire_memory_files(_provider, graph_index, memory_writer),
            _fingerprint=fingerprint,
        )

    def session_memory(self, memory_settings: MemorySettings) -> MemoryProvider:
        """Return the memory provider a new session uses.

        Sessions share this process's provider over the memory files, so they share
        one embedding model. An ``in_memory`` store is each session's own.

        Args:
            memory_settings: The ``memory`` section of the session's config.

        Returns:
            The provider, initialized.
        """
        from hachi.core.memory import resolve_provider

        if self.memory_provider is not None:
            provider: MemoryProvider = self.memory_provider
            return provider
        provider = resolve_provider(memory_settings)
        provider.initialize(brain_dir=self.brain_dir)
        return provider


def resolve_session_store() -> Any:
    """Return the process-wide ``SessionStore`` (preferred) or a fresh fallback, else None.

    Durable ingress idempotency and the interactions routes read and write through it,
    so they use the same database as the rest of the gateway. Tests patch it to point
    at an isolated database.
    """
    try:
        shared = ProcessSharedServices.instance()
        if shared is not None:
            return shared.ensure_session_store()
        from hachi.core.sessions import SessionStore

        return SessionStore()
    except Exception:  # pragma: no cover - store is best-effort; never break the turn
        return None


def _close_optional(resource: object, method: str, label: str) -> None:
    """Invoke *method* on *resource* if present, logging best-effort errors."""
    fn = getattr(resource, method, None)
    if callable(fn):
        try:
            fn()
        except (sqlite3.Error, OSError, RuntimeError):
            logger.debug("ProcessSharedServices: %s failed", label, exc_info=True)


def open_run_state_store() -> AbstractContextManager[RunStateStore]:
    """Open a ``RunStateStore`` that auto-closes when owned (not a test mock factory)."""
    from hachi.core.runtime.store import RunStateStore

    store = RunStateStore()
    if isinstance(RunStateStore, type):
        return contextlib.closing(store)
    return contextlib.nullcontext(store)


def shutdown_session_resources(
    session: object, *, emit_mcp_shutdown: Callable[[int], None]
) -> bool:
    """Close session-owned SessionStore, JobQueue, and MCPManager (skipping shared ones).

    Returns:
        Whether the conversation has ended, and no other agent carries it on.
    """
    has_ended = True
    session_store = getattr(session, "_session_store", None)
    session_id = getattr(session, "_session_id", None)
    if session_store is not None and session_id:
        try:
            has_ended = session_store.end_session(session_id, getattr(session, "_run", None))
            if getattr(session, "_owns_session_store", True):
                session_store.shutdown()
        except (sqlite3.Error, OSError, RuntimeError):
            logger.warning(
                "shutdown: failed to end/shutdown session store for %s",
                session_id,
                exc_info=True,
            )
        # The store can stay open, but this agent no longer has the conversation.
        _close_optional(session, "_release_conversation", "conversation release")

    if getattr(session, "_owns_job_queue", True):
        _close_optional(getattr(session, "_job_queue", None), "shutdown", "session job_queue")

    if getattr(session, "_owns_mcp_manager", True):
        mcp = getattr(session, "mcp_manager", None)
        if mcp is not None:
            if has_ended:
                emit_mcp_shutdown(int(getattr(mcp, "server_count", 0)))
            mcp.shutdown()
    return has_ended


def _shutdown_shared_queues(instances: Iterable[ProcessSharedServices]) -> None:
    """Close shared job queues, session stores, MCP pools, and schedule runners."""
    for inst in instances:
        _close_optional(getattr(inst, "_active_schedule_runner", None), "stop", "schedule runner")
        if hasattr(inst, "_active_schedule_runner"):
            inst._active_schedule_runner = None
        runners = getattr(inst, "_schedule_runners", None)
        if isinstance(runners, list):
            runners.clear()
        if hasattr(inst, "scheduler_runner_started"):
            inst.scheduler_runner_started = False
        _close_optional(getattr(inst, "job_queue", None), "shutdown", "job_queue")
        _close_optional(getattr(inst, "session_store", None), "shutdown", "session_store")
        for store in getattr(inst, "_replaced_stores", ()):
            _close_optional(store, "shutdown", "replaced session_store")
        _close_optional(getattr(inst, "mcp_manager", None), "shutdown", "mcp_manager")
        if hasattr(inst, "_mcp_configured"):
            inst._mcp_configured = False
        definitions = getattr(inst, "mcp_definitions", None)
        if isinstance(definitions, dict):
            definitions.clear()


def close_own_queue(queue: JobQueue) -> None:
    """Close the job queue of an agent that has ended, unless the whole process uses it."""
    with _LOCK:
        is_shared = any(shared.job_queue is queue for shared in _INSTANCES.values())
    if not is_shared:
        queue.shutdown()


def resolve_wake_job_queue(control_plane: GatewayControlPlane | None = None) -> JobQueue | None:
    """Return the durable JobQueue for POST /runs/{run_id}/wake, or None."""
    if control_plane is not None:
        queue = control_plane.resolve_wake_queue()
        if queue is not None:
            return queue
    shared = ProcessSharedServices.instance()
    return shared.ensure_job_queue() if shared is not None else None
