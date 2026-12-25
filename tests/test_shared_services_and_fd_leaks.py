"""Regression tests for shared MCP/SessionStore/JobQueue singletons and FD leaks (BB-363)."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

from hachi.core.agent import SuspendWorkflow
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.gateway.orchestrator import (
    AgentSession,
    _boot_recover_runs,
    _sweep_once,
    boot_agent,
)
from hachi.gateway.shared_services import ProcessSharedServices, resolve_session_store

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _isolate_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point PlatformDirs at an isolated workspace under *tmp_path*."""
    config_dir = tmp_path / "cfg"
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"

    class _TmpDirs:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.user_config_path = str(config_dir)
            self.user_data_path = str(data_dir)
            self.user_cache_path = str(cache_dir)
            self.user_state_path = str(data_dir)

    monkeypatch.setenv("HACHI_DISABLE_DOTENV_AUTOLOAD", "1")
    monkeypatch.setattr("hachi.core.config._paths.PlatformDirs", _TmpDirs)
    ProcessSharedServices.clear()
    return config_dir


class TestSharedProcessSingletons:
    """Sessions must share MCPManager, SessionStore, and JobQueue without cross-close breakage."""

    def test_two_boot_agent_sessions_share_mcp_session_store_and_job_queue(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _isolate_home(tmp_path, monkeypatch)
        first = boot_agent()
        second = boot_agent()
        try:
            shared = ProcessSharedServices.instance()
            assert shared is not None
            assert first.mcp_manager is shared.mcp_manager
            assert second.mcp_manager is shared.mcp_manager
            assert first._session_store is second._session_store
            assert first._job_queue is second._job_queue

            # resolve_session_store must return the shared store, not open a new one each call.
            resolved_a = resolve_session_store()
            resolved_b = resolve_session_store()
            assert resolved_a is first._session_store
            assert resolved_b is resolved_a

            # Closing session 1 must NOT close the shared MCPManager or SessionStore for session 2.
            fake_server = MagicMock()
            fake_server.is_alive = True
            shared.mcp_manager._servers["shared_srv"] = fake_server
            first.shutdown()
            fake_server.stop.assert_not_called()
            assert second._session_store is not None
            assert isinstance(second._session_store.get_recent_sessions(limit=5), list)
        finally:
            second.shutdown()
            ProcessSharedServices.clear()

    def test_standalone_session_shutdown_closes_owned_job_queue(self) -> None:
        agent = AgentSession.__new__(AgentSession)
        agent.loop = MagicMock()
        agent.loop.llm_client = None
        agent.integrations = MagicMock()
        agent.mcp_manager = MagicMock()
        agent.mcp_manager.server_count = 0
        agent.memory = MagicMock()
        agent._chat_lock = threading.Lock()
        agent._is_ending = threading.Event()
        agent._schedule_runner = None
        agent._resident_worker = None
        agent._job_worker = None
        agent._job_queue = MagicMock()
        agent._session_id = None
        agent._session_store = None
        agent._sub_agent_client = None
        agent._browser_controller = None
        agent._event_emitter = lambda *_a, **_kw: None

        agent.shutdown()

        agent._job_queue.shutdown.assert_called_once()
        agent.mcp_manager.shutdown.assert_called_once()


class TestRunStateStoreClosing:
    """Every RunStateStore opened on runtime hot paths must be closed cleanly."""

    def test_resume_run_and_orchestrator_helpers_close_run_state_store(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hachi.core.runtime.resume import resume_run

        db_path = tmp_path / "runs.db"
        opened: list[RunStateStore] = []
        closed: list[RunStateStore] = []

        orig_init = RunStateStore.__init__
        orig_close = RunStateStore.close

        def _tracked_init(self: RunStateStore, path: Path | None = None) -> None:
            orig_init(self, db_path if path is None else path)
            opened.append(self)

        def _tracked_close(self: RunStateStore) -> None:
            closed.append(self)
            orig_close(self)

        monkeypatch.setattr(RunStateStore, "__init__", _tracked_init)
        monkeypatch.setattr(RunStateStore, "close", _tracked_close)

        # 1. _persist_suspended_run_if_any
        agent = AgentSession.__new__(AgentSession)
        agent._session_id = "sess-run-1"
        agent._event_emitter = lambda *_a, **_kw: None
        agent.loop = MagicMock(
            last_suspend=SuspendWorkflow(reason="need approval", wait_kind="user", wait_key="k1")
        )
        agent._persist_suspended_run_if_any(turn_id="t1")

        # 2. _boot_recover_runs
        wait_reg = MagicMock()
        queue = MagicMock()
        _boot_recover_runs(queue, MagicMock(), wait_reg, lambda *_a, **_kw: None)

        # 3. _sweep_once (owned default store)
        _sweep_once(queue)

        # 4. resume_run (early return on COMPLETED run still closes store)
        seed = RunStateStore(db_path)
        seed.upsert(
            RunState(
                run_id="run-done-1",
                session_id="sess-run-1",
                status=RunStatus.COMPLETED,
                wait=WaitCondition(kind=WaitKind.USER, key="k2", created_at="2026-01-01T00:00:00Z"),
                resume_cursor=0,
                payload={},
                updated_at="2026-01-01T00:00:00Z",
            )
        )
        seed.close()
        out = resume_run("run-done-1", {"ok": True})
        assert "no-op" in out

        assert len(opened) >= 5
        assert len(closed) == len(opened), (
            f"Leaked {len(opened) - len(closed)} unclosed RunStateStore instance(s)"
        )
