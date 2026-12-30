"""AgentSession.shutdown() must shut down the per-session tool thread pool.

Regression coverage: ``AgentSession.shutdown()`` closes the session store,
LLM clients, browser controller, memory vault, integrations, and MCP manager,
but it never called ``self.loop.shutdown()``, which is what actually shuts
down ``ExecutionLoop._tool_pool`` (a ``ThreadPoolExecutor`` with 4 worker
threads created per session). Every session ended this way leaked its tool
thread pool for the lifetime of the process.
"""

from __future__ import annotations

import threading
from typing import Any
from unittest.mock import MagicMock

from hachi.core.agent import ToolRegistry
from hachi.core.agent._loop import ExecutionLoop
from hachi.core.llm._routing.capability import Capability
from hachi.core.llm._routing.descriptor import ModelDescriptor
from hachi.core.llm._routing.policy import RoutingPolicy
from hachi.core.llm._routing.registry import ModelRegistry
from hachi.core.llm._routing.router import ModelRouter
from hachi.core.providers.base import ProviderHealth
from hachi.core.providers.registry import ProviderRegistry
from hachi.core.resilience import RetryPolicy
from hachi.gateway.orchestrator import AgentSession


def _minimal_agent_session() -> AgentSession:
    """Build a minimal AgentSession instance touching only what shutdown() reads.

    Mirrors the ``_agent_with()`` pattern in tests/test_mcp_lifecycle.py:
    ``AgentSession.__new__`` + manual attribute wiring, avoiding a full
    ``boot_agent`` bootstrap (LLM client, vault, DB, etc.) for a pure
    lifecycle/plumbing test.
    """
    agent = AgentSession.__new__(AgentSession)
    agent.loop = MagicMock()
    agent.loop.llm_client = None
    agent.memory = MagicMock()
    agent.memory.history = []
    agent.memory.vault = None
    agent.vault = None
    agent.integrations = MagicMock()
    agent.mcp_manager = MagicMock()
    agent.mcp_manager.server_count = 0
    agent._chat_lock = threading.Lock()
    agent._is_ending = threading.Event()
    agent._schedule_runner = None
    agent._resident_worker = None
    agent._job_worker = None
    agent._session_id = None
    agent._session_store = None
    agent._sub_agent_client = None
    agent._browser_controller = None
    agent._event_emitter = lambda *_a, **_kw: None
    return agent


class _PooledClient:
    """Minimal pooled client recording close()."""

    def __init__(self, model: str) -> None:
        self.model = model
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _PoolProvider:
    """Provider double that gives the router closable pooled clients."""

    name = "openai"
    kind = "openai"
    configured_models: tuple[str, ...] = ()

    def __init__(self) -> None:
        self.clients: list[_PooledClient] = []
        self._health = ProviderHealth(provider=self.name)

    def capabilities(self) -> set[Capability]:
        return {Capability.REASONING, Capability.CODING}

    def models(self) -> list[ModelDescriptor]:
        return []

    def build_llm_client(self, model_id: str, **opts: Any) -> _PooledClient:
        client = _PooledClient(model_id)
        self.clients.append(client)
        return client

    def health(self) -> ProviderHealth:
        return self._health

    def update_health(self, health: ProviderHealth) -> None:
        self._health = health


def _router_with_pool(provider: _PoolProvider) -> ModelRouter:
    registry = ModelRegistry()
    for model_id in ("gpt-4o-mini", "gpt-4o"):
        registry.register(
            ModelDescriptor(
                id=model_id,
                provider="openai",
                capabilities=frozenset({Capability.REASONING, Capability.CODING}),
                context_window=128_000,
                max_output=16_384,
            )
        )
    providers = ProviderRegistry()
    providers.register(provider)
    return ModelRouter(
        registry=registry,
        policy=RoutingPolicy(
            default_model="gpt-4o-mini",
            capabilities={Capability.CODING: ["gpt-4o"]},
        ),
        providers=providers,
        resilience=RetryPolicy(),
    )


class TestAgentSessionShutdown:
    def test_shutdown_shuts_down_tool_pool(self) -> None:
        agent = _minimal_agent_session()

        agent.shutdown()

        agent.loop.shutdown.assert_called_once()

    def test_shutdown_closes_pooled_model_clients_and_clears_pool(self) -> None:
        provider = _PoolProvider()
        router = _router_with_pool(provider)
        default_client = router.default_client()
        router.select(Capability.CODING)
        agent = _minimal_agent_session()
        agent.loop = ExecutionLoop(
            llm_client=default_client,
            registry=ToolRegistry(),
            memory=MagicMock(),
            router=router,
        )

        agent.shutdown()

        assert len(provider.clients) == 2
        assert all(client.closed for client in provider.clients)
        assert router._client_pool._entries == {}  # type: ignore[attr-defined]


class TestUnstartedScheduleRunner:
    """BB-119: every session owns a ScheduleRunner but only the first is started."""

    def test_runner_stop_on_unstarted_runner_does_not_raise(self) -> None:
        from hachi.jobs.scheduler import Scheduler, ScheduleRunner

        sched = Scheduler.__new__(Scheduler)
        runner = ScheduleRunner(sched, fire=lambda _s: None, tick_interval_seconds=60)

        runner.stop(timeout=0.1)  # never started: must not raise

        assert runner._stop.is_set()

    def test_runner_stop_still_stops_a_started_runner(self) -> None:
        from hachi.jobs.scheduler import Scheduler, ScheduleRunner

        sched = Scheduler.__new__(Scheduler)
        runner = ScheduleRunner(sched, fire=lambda _s: None, tick_interval_seconds=60)
        runner.start()
        runner.stop(timeout=3.0)

        assert not runner._thread.is_alive()

    def test_shutdown_with_unstarted_runner_still_reaches_later_cleanup(self) -> None:
        from hachi.jobs.scheduler import Scheduler, ScheduleRunner

        agent = _minimal_agent_session()
        sched = Scheduler.__new__(Scheduler)
        agent._schedule_runner = ScheduleRunner(
            sched, fire=lambda _s: None, tick_interval_seconds=60
        )

        agent.shutdown()

        agent.loop.shutdown.assert_called_once()


class _FakeRunner:
    """Deterministic ScheduleRunner double recording start/stop lifecycle calls."""

    def __init__(self) -> None:
        import threading

        self._stop = threading.Event()
        self.start_calls = 0
        self.stop_calls = 0
        self.running = False
        self.events: list[str] = []

    def start(self) -> None:
        self.start_calls += 1
        self.running = True
        self.events.append("start")

    def stop(self, timeout: float = 2.0) -> None:
        self.stop_calls += 1
        self.running = False
        self._stop.set()
        self.events.append("stop")


class TestScheduleRunnerHandoff:
    """Schedule runner lifecycle handoff across session shutdowns."""

    def _shared(self):
        from hachi.gateway.shared_services import ProcessSharedServices

        return ProcessSharedServices(
            skill_engine=None,
            mcp_manager=None,
            graph_index=None,
            memory_writer=None,
            brain_dir="test-brain",
        )

    def test_closing_only_session_allows_next_session_to_start_runner(self) -> None:
        shared = self._shared()
        r1 = _FakeRunner()
        assert shared.register_schedule_runner(r1) is True
        assert shared.scheduler_runner_started is True
        assert r1.running is True

        agent1 = _minimal_agent_session()
        agent1._shared_services = shared
        agent1._schedule_runner = r1
        agent1.shutdown()

        assert r1.stop_calls == 1
        assert shared.scheduler_runner_started is False

        r2 = _FakeRunner()
        assert shared.register_schedule_runner(r2) is True
        assert shared.scheduler_runner_started is True
        assert r2.running is True

    def test_closing_active_session_promotes_waiting_sibling_without_overlap(self) -> None:
        shared = self._shared()
        r1 = _FakeRunner()
        r2 = _FakeRunner()
        assert shared.register_schedule_runner(r1) is True
        assert shared.register_schedule_runner(r2) is False
        assert r1.running is True
        assert r2.running is False

        agent1 = _minimal_agent_session()
        agent1._shared_services = shared
        agent1._schedule_runner = r1
        agent1.shutdown()

        assert r1.stop_calls == 1
        assert r1.running is False
        assert r2.start_calls == 1
        assert r2.running is True
        assert shared.scheduler_runner_started is True

    def test_closing_standby_session_leaves_active_runner_running(self) -> None:
        shared = self._shared()
        r1 = _FakeRunner()
        r2 = _FakeRunner()
        assert shared.register_schedule_runner(r1) is True
        assert shared.register_schedule_runner(r2) is False

        agent2 = _minimal_agent_session()
        agent2._shared_services = shared
        agent2._schedule_runner = r2
        agent2.shutdown()

        assert r2.stop_calls == 1
        assert r1.stop_calls == 0
        assert r1.running is True
        assert shared.scheduler_runner_started is True

    def test_shutdown_shared_queues_stops_active_runner_and_resets_state(self) -> None:
        from hachi.gateway.shared_services import _shutdown_shared_queues

        shared = self._shared()
        r1 = _FakeRunner()
        assert shared.register_schedule_runner(r1) is True

        _shutdown_shared_queues([shared])

        assert r1.stop_calls == 1
        assert r1.running is False
        assert shared.scheduler_runner_started is False
        assert shared._active_schedule_runner is None
        assert shared._schedule_runners == []
