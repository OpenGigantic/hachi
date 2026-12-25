"""Regression tests for Wave 2 PR 3: cancellation, stream cleanup, and sub-agent isolation."""

from __future__ import annotations

import json
import threading
import time
from typing import TYPE_CHECKING, Any

from hachi.core.agent import (
    ExecutionLoop,
    LeaseManager,
    SubAgentMemory,
    SubAgentRuntime,
    SubAgentStatus,
    ToolRegistry,
)
from hachi.core.llm import AnthropicClient, CostTracker, OpenAICompatibleClient
from hachi.core.llm._client import LLMResponse, TokenUsage, ToolCall
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from hachi.og_engine.engine import SkillEngine
from hachi.tools._delegation_controls import attach_delegation_cancel_event
from hachi.tools.delegation_tools import register_delegation_tools
from hachi.tools.og_tools import register_og_tools

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def _noop_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(
        {"name": "noop", "description": "noop", "input_schema": _EMPTY_SCHEMA},
        lambda **_kw: "ok",
    )
    return reg


def test_stream_generate_closes_generator_on_cancel_and_timeout() -> None:
    """Mid-stream cancel and wall-clock timeout must explicitly close the LLM stream generator."""
    closed_reasons: list[str] = []
    # Keep references to created generators so refcount GC cannot mask missing gen.close().
    held_generators: list[Any] = []

    class _TrackedStreamLLM:
        model = "tracked-stream"

        def __init__(self, label: str) -> None:
            self._label = label

        def generate(self, **_kw: Any) -> LLMResponse:
            return LLMResponse(content="ok")

        def generate_stream(self, **_kw: Any) -> Generator[str, None, LLMResponse]:
            def _gen() -> Generator[str, None, LLMResponse]:
                try:
                    for i in range(10):
                        time.sleep(0.02)
                        yield f"chunk-{i} "
                    return LLMResponse(content="done")
                finally:
                    closed_reasons.append(self._label)

            g = _gen()
            held_generators.append(g)
            return g

    # 1. Mid-stream cancel closes generator
    cancel_llm = _TrackedStreamLLM("cancel")
    cancel_loop = ExecutionLoop(
        cancel_llm,  # type: ignore[arg-type]
        _noop_registry(),
        SubAgentMemory(),
        base_system_prompt="test",
        max_wall_seconds=0.0,
    )
    cancel_loop.add_user_message("go")

    def _cancel_on_delta(event_type: str, _data: dict[str, Any]) -> None:
        if event_type == "text_delta":
            cancel_loop.cancel()

    cancel_loop.on_event = _cancel_on_delta
    cancel_result = cancel_loop.run(max_iterations=3)
    assert "[CANCELLED]" in cancel_result
    assert "cancel" in closed_reasons

    # 2. Wall-clock timeout closes generator
    timeout_llm = _TrackedStreamLLM("timeout")
    timeout_loop = ExecutionLoop(
        timeout_llm,  # type: ignore[arg-type]
        _noop_registry(),
        SubAgentMemory(),
        base_system_prompt="test",
        max_wall_seconds=0.015,
    )
    timeout_loop.add_user_message("go")
    timeout_result = timeout_loop.run(max_iterations=3)
    assert "[TIME LIMIT REACHED]" in timeout_result
    assert "timeout" in closed_reasons


def test_parent_cancel_event_stops_sub_agent_runtime_without_clearing_parent() -> None:
    """Cancelling the parent event stops a sub-agent cleanly without clearing the parent flag."""
    parent_cancel = threading.Event()

    class _SlowSubLLM:
        model = "slow-sub"

        def __init__(self) -> None:
            self.calls = 0

        def generate(self, **_kw: Any) -> LLMResponse:
            self.calls += 1
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"c{self.calls}", name="noop", input={})],
            )

        def generate_stream(self, **_kw: Any) -> Generator[str, None, LLMResponse]:
            self.calls += 1
            for i in range(20):
                time.sleep(0.02)
                yield f"tok-{i} "
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"c{self.calls}", name="noop", input={})],
            )

    llm = _SlowSubLLM()
    runtime = SubAgentRuntime(
        role="analyst",
        task="long analysis",
        llm_client=llm,  # type: ignore[arg-type]
        tool_registry=_noop_registry(),
        max_iterations=10,
    )
    runtime.attach_cancel_event(parent_cancel)

    reports: list[Any] = []
    worker = threading.Thread(target=lambda: reports.append(runtime.run()), daemon=True)
    worker.start()
    time.sleep(0.05)
    parent_cancel.set()
    worker.join(timeout=3.0)

    assert not worker.is_alive(), "Sub-agent did not stop when parent cancel_event fired"
    assert len(reports) == 1
    assert reports[0].status == SubAgentStatus.ERROR
    assert "[CANCELLED]" in reports[0].summary
    assert parent_cancel.is_set(), "Sub-agent loop must not clear parent cancel_event"


def test_sub_agent_create_client_unwraps_resilient_client() -> None:
    """SubAgentRuntime._create_client must unwrap ResilientClient to preserve provider & key."""
    compat = OpenAICompatibleClient(
        base_url="https://api.example.com/v1",
        model="gpt-4o",
        api_key="sk-compat-secret",
    )
    policy = RetryPolicy(max_retries=1)
    wrapped_compat = ResilientClient(
        inner=compat,
        policy=policy,
        recorder=HealthRecorder("openai", policy),
    )
    sub_compat = SubAgentRuntime._create_client("gpt-4o-mini", session_client=wrapped_compat)
    assert isinstance(sub_compat, OpenAICompatibleClient)
    assert sub_compat.model == "gpt-4o-mini"
    assert sub_compat.base_url == "https://api.example.com/v1"
    assert sub_compat.api_key == "sk-compat-secret"

    anth = AnthropicClient(api_key="sk-ant-secret", model="claude-sonnet-4-5")
    wrapped_anth = ResilientClient(
        inner=anth,
        policy=policy,
        recorder=HealthRecorder("anthropic", policy),
    )
    sub_anth = SubAgentRuntime._create_client("claude-haiku-4-5", session_client=wrapped_anth)
    assert isinstance(sub_anth, AnthropicClient)
    assert sub_anth.model == "claude-haiku-4-5"
    assert sub_anth.api_key == "sk-ant-secret"


def test_delegate_parallel_tasks_propagates_skill_engine_and_lease_manager(
    tmp_path: Path,
) -> None:
    """delegate_parallel_tasks must bind role-scoped SkillEngine views and enforce LeaseManager."""
    og_file = tmp_path / "secret_ops.og"
    og_file.write_text(
        "::meta id: secret_ops\n"
        "::meta title: Secret Ops\n"
        "\n"
        "::node id: orch_only\n"
        "::role procedure\n"
        "::scope orchestrator\n"
        "::keywords secret-orch-token\n"
        "::dense Orchestrator only secret\n"
        "::full TOP_SECRET_ORCH_ONLY\n"
        "\n"
        "::node id: shared_info\n"
        "::role procedure\n"
        "::scope all\n"
        "::keywords shared-info-token\n"
        "::dense Shared info\n"
        "::full PUBLIC_SHARED_INFO\n",
        encoding="utf-8",
    )

    engine = SkillEngine(agent_role="orchestrator")
    engine.load_file(og_file)
    leases = LeaseManager()
    # Pre-acquire a lease on "projects/billing" so a parallel task targeting it must be blocked.
    acquired, _ = leases.acquire("other-agent", ["projects/billing"])
    assert acquired

    seen_search_outputs: list[str] = []

    class _ProbeSkillLLM:
        model = "probe-skill"

        def __init__(self) -> None:
            self._called = False

        def generate(self, **_kw: Any) -> LLMResponse:
            return LLMResponse(content="done")

        def generate_stream(self, **kw: Any) -> Generator[str, None, LLMResponse]:
            msgs = kw.get("messages", [])
            if not self._called:
                self._called = True
                return LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="s1",
                            name="search_skills",
                            input={"query": "secret-orch-token"},
                        )
                    ],
                )
            for msg in msgs:
                if isinstance(msg.content, list):
                    for block in msg.content:
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            seen_search_outputs.append(str(block.get("content", "")))
            yield "checked"
            return LLMResponse(content="checked")

    registry = ToolRegistry()
    register_og_tools(registry, engine)
    register_delegation_tools(
        registry,
        sub_agent_llm=_ProbeSkillLLM(),
        skill_engine=engine,
        lease_manager=leases,
    )

    parallel_fn = registry._tools["delegate_parallel_tasks"]
    raw = parallel_fn(
        tasks=[
            {"role": "analyst", "task": "search skills"},
            {
                "role": "coder",
                "task": "write billing",
                "write_targets": ["projects/billing/invoice.py"],
            },
        ]
    )
    parsed = json.loads(raw)
    by_role = {item["role"]: item for item in parsed["results"]}

    assert seen_search_outputs, "Expected sub-agent to call search_skills"
    assert all("orch_only" not in out for out in seen_search_outputs), (
        f"Parallel sub-agent leaked orchestrator-scoped skill node: {seen_search_outputs}"
    )
    assert "Delegation blocked" in by_role["coder"]["output"], (
        f"Expected LeaseManager conflict block, got: {by_role['coder']}"
    )


def test_parallel_delegation_shares_per_turn_budget_without_multiplying_cap() -> None:
    """Spawning N parallel sub-agents must share max_tokens_per_turn instead of multiplying by N."""
    tracker = CostTracker()

    class _TokenBurnerLLM:
        model = "burner"

        def __init__(self) -> None:
            self._lock = threading.Lock()
            self.calls = 0

        def generate(self, **_kw: Any) -> LLMResponse:
            with self._lock:
                self.calls += 1
                cid = self.calls
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"t{cid}", name="noop", input={})],
                usage=TokenUsage(input_tokens=1000, output_tokens=0),
            )

        def generate_stream(self, **_kw: Any) -> Generator[str, None, LLMResponse]:
            with self._lock:
                self.calls += 1
                cid = self.calls
            time.sleep(0.01)
            yield ""
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"t{cid}", name="noop", input={})],
                usage=TokenUsage(input_tokens=1000, output_tokens=0),
            )

    llm = _TokenBurnerLLM()
    registry = _noop_registry()
    register_delegation_tools(
        registry,
        sub_agent_llm=llm,
        cost_tracker=tracker,
        max_tokens=0,
        max_tokens_per_turn=2500,
    )

    parallel_fn = registry._tools["delegate_parallel_tasks"]
    # 6 tasks span 2 waves of _PARALLEL_MAX_WORKERS=3. Without anchoring the shared
    # per-turn budget at batch start, wave 2 snapshots a fresh _turn_tokens_start and
    # spends another full 2500+ tokens on top of wave 1 (6000-9000+ total).
    parallel_fn(tasks=[{"role": "analyst", "task": f"burn {i}"} for i in range(6)])

    assert tracker.snapshot().total_tokens <= 5000, (
        f"Parallel sub-agents multiplied per-turn cap across waves: "
        f"{tracker.snapshot().total_tokens} tokens across {llm.calls} calls"
    )


def test_delegate_parallel_tasks_stops_promptly_on_parent_cancel() -> None:
    """Cancelling the parent cancel_event stops delegate_parallel_tasks without waiting timeout."""
    parent_cancel = threading.Event()

    class _LongStreamLLM:
        model = "long-stream"

        def generate(self, **_kw: Any) -> LLMResponse:
            return LLMResponse(content="done")

        def generate_stream(self, **_kw: Any) -> Generator[str, None, LLMResponse]:
            for _ in range(100):
                time.sleep(0.05)
                yield "tick "
            return LLMResponse(content="done")

    registry = _noop_registry()
    register_delegation_tools(
        registry,
        sub_agent_llm=_LongStreamLLM(),
    )
    attach_delegation_cancel_event(registry, parent_cancel)
    parallel_fn = registry._tools["delegate_parallel_tasks"]

    def _trigger_cancel() -> None:
        time.sleep(0.12)
        parent_cancel.set()

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    t0 = time.monotonic()
    canceller.start()
    raw = parallel_fn(
        tasks=[
            {"role": "analyst", "task": "long task 1"},
            {"role": "analyst", "task": "long task 2"},
        ],
        timeout_sec=30,
    )
    elapsed = time.monotonic() - t0
    canceller.join(timeout=2.0)

    parsed = json.loads(raw)
    assert elapsed < 2.0, f"Parallel delegation waited {elapsed:.2f}s instead of cancelling"
    statuses = {item["status"] for item in parsed["results"]}
    assert statuses <= {"cancelled", "error"}
