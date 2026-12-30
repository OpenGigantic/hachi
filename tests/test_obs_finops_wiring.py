"""Tests for Wave 3 observability and FinOps production wiring."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from hachi.core.agent import ExecutionLoop, ToolRegistry
from hachi.core.agent._spend_guard import record_cut_call
from hachi.core.agent._sub_agent import SubAgentRuntime
from hachi.core.events import RuntimeEvent, now_iso
from hachi.core.llm import (
    CostTracker,
    LLMResponse,
    Message,
    TokenUsage,
    ToolCall,
    record_background_usage,
)
from hachi.core.llm._routing.capability import Capability
from hachi.core.llm._routing.descriptor import ModelDescriptor, Pricing
from hachi.core.llm._routing.policy import RoutingPolicy
from hachi.core.llm._routing.registry import ModelRegistry
from hachi.core.llm._routing.router import ModelRouter
from hachi.core.memory import FTS5MemoryProvider, MemoryIndex, MemoryManager, MemoryWriter
from hachi.core.obs import instrumentation, metrics, tracing
from hachi.core.obs.sink import ObservabilitySink
from hachi.core.obs.spans import (
    ATTR_GEN_AI_AGENT_NAME,
    ATTR_GEN_AI_OPERATION_NAME,
    ATTR_GEN_AI_REQUEST_MODEL,
    ATTR_GEN_AI_RESPONSE_MODEL,
    ATTR_GEN_AI_TOOL_NAME,
    ATTR_GEN_AI_USAGE_CACHE_CREATION_TOKENS,
    ATTR_GEN_AI_USAGE_CACHE_READ_TOKENS,
    ATTR_GEN_AI_USAGE_INPUT_TOKENS,
    ATTR_GEN_AI_USAGE_OUTPUT_TOKENS,
    SPAN_LLM_GENERATE,
    SPAN_MEMORY_RECALL,
    SPAN_PERMISSION_CHECK,
    SPAN_SUBAGENT,
    SPAN_TOOL_CALL,
)
from hachi.core.obs.trace import TraceContext, bind
from hachi.core.resilience import RetryPolicy
from hachi.jobs import Job
from hachi.jobs.queue import InMemoryJobQueue
from hachi.tools._parallel_delegation import run_tasks


class _FakeCounter:
    def __init__(self) -> None:
        self.calls: list[tuple[int | float, dict[str, Any]]] = []

    def add(self, value: int | float, attrs: dict[str, Any] | None = None) -> None:
        self.calls.append((value, dict(attrs or {})))


class _FakeHistogram:
    def __init__(self) -> None:
        self.calls: list[tuple[float, dict[str, Any]]] = []

    def record(self, value: float, attrs: dict[str, Any] | None = None) -> None:
        self.calls.append((value, dict(attrs or {})))


@pytest.fixture
def fake_metrics(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Install lightweight in-memory metric instruments (works without OTel SDK)."""
    instruments: dict[str, Any] = {
        "turns": _FakeCounter(),
        "tools": _FakeCounter(),
        "errors": _FakeCounter(),
        "routes": _FakeCounter(),
        "turn_latency": _FakeHistogram(),
        "tool_latency": _FakeHistogram(),
        "llm_latency": _FakeHistogram(),
        "memory_latency": _FakeHistogram(),
        "tokens": _FakeCounter(),
        "cost": _FakeCounter(),
        "cache_hits": _FakeCounter(),
        "cache_calls": _FakeCounter(),
    }
    monkeypatch.setattr(metrics, "_turn_counter", instruments["turns"])
    monkeypatch.setattr(metrics, "_tool_counter", instruments["tools"])
    monkeypatch.setattr(metrics, "_error_counter", instruments["errors"])
    monkeypatch.setattr(metrics, "_route_counter", instruments["routes"])
    monkeypatch.setattr(metrics, "_turn_latency", instruments["turn_latency"])
    monkeypatch.setattr(metrics, "_tool_latency", instruments["tool_latency"])
    monkeypatch.setattr(metrics, "_llm_latency", instruments["llm_latency"])
    monkeypatch.setattr(metrics, "_memory_latency", instruments["memory_latency"])
    monkeypatch.setattr(metrics, "_token_counter", instruments["tokens"])
    monkeypatch.setattr(metrics, "_cost_counter", instruments["cost"])
    monkeypatch.setattr(metrics, "_cache_hit_counter", instruments["cache_hits"])
    monkeypatch.setattr(metrics, "_cache_call_counter", instruments["cache_calls"])
    instrumentation._reset_for_tests()
    yield instruments
    instrumentation._reset_for_tests()


@pytest.fixture
def recorded_spans(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Capture spans and stamped attributes even when OTel SDK is not installed."""
    spans: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def _fake_span(name: str, **attrs: Any):
        entry: dict[str, Any] = {"name": name, "attrs": dict(attrs), "events": []}
        stack.append(entry)
        spans.append(entry)
        try:
            yield entry
        finally:
            stack.pop()

    def _fake_add_attrs(**attrs: Any) -> None:
        if stack:
            stack[-1]["attrs"].update(attrs)

    def _fake_add_event(name: str, **attrs: Any) -> None:
        if stack:
            stack[-1]["events"].append((name, dict(attrs)))

    monkeypatch.setattr(tracing, "span", _fake_span)
    monkeypatch.setattr(tracing, "add_span_attributes", _fake_add_attrs)
    monkeypatch.setattr(tracing, "add_span_event", _fake_add_event)
    monkeypatch.setattr(tracing, "is_active", lambda: True)
    return spans


class _StubLLMClient:
    """Minimal synchronous LLM client returning one canned response."""

    def __init__(self, model: str, text: str, usage: TokenUsage) -> None:
        self.model = model
        self._text = text
        self._usage = usage

    def generate_stream(self, **_kwargs: Any):
        yield self._text
        return LLMResponse(
            content=self._text,
            tool_calls=[],
            usage=self._usage,
            stop_reason="end_turn",
            model=self.model,
        )


def test_observed_llm_call_records_semconv_metrics_and_errors(
    fake_metrics: dict[str, Any],
    recorded_spans: list[dict[str, Any]],
) -> None:
    """LLM calls emit GenAI SemConv span attributes, latency, and error classification."""
    usage = TokenUsage(
        input_tokens=120,
        output_tokens=45,
        cache_read_tokens=80,
        cache_creation_tokens=10,
    )
    with instrumentation.observed_llm_call("claude-haiku-5-5", provider="anthropic"):
        instrumentation.stamp_llm_usage("claude-haiku-5-5", usage, request_model="claude-haiku-5-5")

    assert len(recorded_spans) == 1
    llm_span = recorded_spans[0]
    assert llm_span["name"] == SPAN_LLM_GENERATE
    assert llm_span["attrs"][ATTR_GEN_AI_OPERATION_NAME] == "chat"
    assert llm_span["attrs"][ATTR_GEN_AI_REQUEST_MODEL] == "claude-haiku-5-5"
    assert llm_span["attrs"][ATTR_GEN_AI_RESPONSE_MODEL] == "claude-haiku-5-5"
    assert llm_span["attrs"][ATTR_GEN_AI_USAGE_INPUT_TOKENS] == 120
    assert llm_span["attrs"][ATTR_GEN_AI_USAGE_OUTPUT_TOKENS] == 45
    assert llm_span["attrs"][ATTR_GEN_AI_USAGE_CACHE_READ_TOKENS] == 80
    assert llm_span["attrs"][ATTR_GEN_AI_USAGE_CACHE_CREATION_TOKENS] == 10
    assert llm_span["attrs"]["llm_input_tokens"] == 120
    assert len(fake_metrics["llm_latency"].calls) == 1

    class _RateLimitError(RuntimeError):
        status_code = 429

    with pytest.raises(_RateLimitError):
        with instrumentation.observed_llm_call("claude-haiku-5-5"):
            raise _RateLimitError("429")

    assert fake_metrics["errors"].calls == [
        (1, {"model": "claude-haiku-5-5", "kind": "rate_limit"})
    ]


def test_execution_loop_wires_tool_permission_and_llm_telemetry(
    fake_metrics: dict[str, Any],
    recorded_spans: list[dict[str, Any]],
) -> None:
    """ExecutionLoop emits permission.check, tool.call, llm.generate, and cost/token metrics."""
    registry = ToolRegistry()
    registry.register(
        {"name": "echo", "description": "Echo", "input_schema": {"type": "object"}},
        lambda text="": f"echo:{text}",
    )

    class _ToolThenAnswerClient:
        model = "claude-haiku-5-5"

        def __init__(self) -> None:
            self._step = 0

        def generate_stream(self, **_kwargs: Any):
            self._step += 1
            if self._step == 1:
                tc = ToolCall(id="tc-1", name="echo", input={"text": "hi"})
                if False:
                    yield ""
                return LLMResponse(
                    content="",
                    tool_calls=[tc],
                    usage=TokenUsage(input_tokens=50, output_tokens=15, cache_read_tokens=20),
                    stop_reason="tool_use",
                    model=self.model,
                )
            yield "done"
            return LLMResponse(
                content="done",
                tool_calls=[],
                usage=TokenUsage(input_tokens=60, output_tokens=10, cache_read_tokens=0),
                stop_reason="end_turn",
                model=self.model,
            )

    tracker = CostTracker()
    loop = ExecutionLoop(
        llm_client=_ToolThenAnswerClient(),  # type: ignore[arg-type]
        registry=registry,
        memory=MemoryManager(llm_client=None),
        cost_tracker=tracker,
    )
    try:
        loop.add_user_message("say hi")
        answer = loop.run()
    finally:
        loop.shutdown(wait=True)

    assert answer == "done"
    span_names = [s["name"] for s in recorded_spans]
    assert SPAN_LLM_GENERATE in span_names
    assert SPAN_PERMISSION_CHECK in span_names
    assert SPAN_TOOL_CALL in span_names

    tool_span = next(s for s in recorded_spans if s["name"] == SPAN_TOOL_CALL)
    assert tool_span["attrs"][ATTR_GEN_AI_TOOL_NAME] == "echo"
    assert fake_metrics["tools"].calls == [(1, {"tool": "echo", "error": "false"})]
    assert len(fake_metrics["tool_latency"].calls) == 1
    assert len(fake_metrics["llm_latency"].calls) == 2
    assert len(fake_metrics["cache_calls"].calls) == 2
    assert len(fake_metrics["cache_hits"].calls) == 1
    assert any(attrs["feature"] == "chat" for _val, attrs in fake_metrics["cost"].calls)


def test_subagent_attributes_spend_to_subagent_feature_and_emits_delegate_span(
    tmp_path: Any,
    fake_metrics: dict[str, Any],
    recorded_spans: list[dict[str, Any]],
) -> None:
    """SubAgentRuntime records spend under feature='subagent' and opens agent.delegate span."""
    roles_dir = tmp_path / "skills" / "roles"
    roles_dir.mkdir(parents=True)
    (roles_dir / "helper.og").write_text("::node helper\n::dense\nHelper role.\n", encoding="utf-8")
    tracker = CostTracker()
    client = _StubLLMClient(
        model="claude-haiku-5-5",
        text="report ready",
        usage=TokenUsage(input_tokens=100, output_tokens=30),
    )
    runtime = SubAgentRuntime(
        role="helper",
        task="summarize",
        llm_client=client,  # type: ignore[arg-type]
        tool_registry=ToolRegistry(),
        workspace_dir=tmp_path,
        cost_tracker=tracker,
    )
    report = runtime.run()

    assert report.summary == "report ready"
    features = tracker.per_feature_snapshot()
    assert "subagent" in features
    assert "chat" not in features
    assert any(attrs["feature"] == "subagent" for _val, attrs in fake_metrics["cost"].calls)

    delegate_span = next(s for s in recorded_spans if s["name"] == SPAN_SUBAGENT)
    assert delegate_span["attrs"][ATTR_GEN_AI_AGENT_NAME] == "helper"
    assert delegate_span["attrs"][ATTR_GEN_AI_OPERATION_NAME] == "invoke_agent"


def test_record_cut_call_uses_the_loop_feature_label() -> None:
    """A cut call records its spend under the loop's usage feature label."""
    tracker = CostTracker()
    client = _StubLLMClient(
        model="claude-haiku-5-5",
        text="",
        usage=TokenUsage(input_tokens=10, output_tokens=0),
    )

    record_cut_call(
        tracker,
        client,  # type: ignore[arg-type]
        {
            "messages": [Message(role="user", content="hello")],
            "system_prompt": "",
            "tools": [],
        },
        "",
        feature="subagent",
    )

    features = tracker.per_feature_snapshot()
    assert "subagent" in features
    assert "chat" not in features


def test_record_background_usage_forwards_feature_to_metrics(
    fake_metrics: dict[str, Any],
) -> None:
    """record_background_usage records token and cost metrics with the caller's feature label."""
    fake_store = MagicMock()
    usage = TokenUsage(input_tokens=200, output_tokens=50)
    cost = record_background_usage(
        "claude-haiku-5-5",
        usage,
        store=fake_store,
        feature="compaction",
    )
    assert cost > 0
    assert any(
        attrs["feature"] == "compaction" and attrs["model"] == "claude-haiku-5-5"
        for _val, attrs in fake_metrics["cost"].calls
    )
    assert any(
        attrs["kind"] == "input" and val == 200 for val, attrs in fake_metrics["tokens"].calls
    )


def test_model_router_records_route_selection_metric(fake_metrics: dict[str, Any]) -> None:
    """ModelRouter.select increments hachi.route_selections.total."""
    desc = ModelDescriptor(
        id="claude-haiku-5-5",
        provider="anthropic",
        capabilities=frozenset({Capability.REASONING}),
        context_window=200_000,
        max_output=8192,
        pricing=Pricing(input_per_mtok=1.0, output_per_mtok=5.0),
    )
    registry = ModelRegistry()
    registry.register(desc)

    class _FakeProvider:
        name = "anthropic"
        kind = "anthropic"

        def build_llm_client(self, model_id: str, **_kwargs: Any) -> Any:
            return SimpleNamespace(model=model_id)

    fake_provider = _FakeProvider()

    class _FakeProviders:
        def llm_providers(self) -> list[Any]:
            return [fake_provider]

        def get(self, _name: str) -> Any:
            return fake_provider

        def get_by_name(self, _name: str) -> Any:
            return fake_provider

        def health(self) -> dict[str, Any]:
            return {}

        def get_recorder(self, _name: str) -> Any:
            return None

    providers = _FakeProviders()

    policy = RoutingPolicy(
        default_model="claude-haiku-5-5", capabilities={"reasoning": ["claude-haiku-5-5"]}
    )
    router = ModelRouter(registry, policy, providers, RetryPolicy())
    try:
        resolved = router.select(Capability.REASONING)
    finally:
        router.close()

    assert resolved.descriptor.id == "claude-haiku-5-5"
    assert fake_metrics["routes"].calls == [
        (1, {"capability": "reasoning", "model": "claude-haiku-5-5"})
    ]


def test_memory_provider_search_emits_recall_span_and_latency(
    tmp_path: Any,
    fake_metrics: dict[str, Any],
    recorded_spans: list[dict[str, Any]],
) -> None:
    """FTS5MemoryProvider.search records memory.recall span and latency histogram."""
    memory_dir = tmp_path / "memory"
    index = MemoryIndex(memory_dir, db_path=tmp_path / "memory_index.db")
    writer = MemoryWriter(memory_dir)
    provider = FTS5MemoryProvider()
    provider.attach_memory_files(index, writer)
    provider.upsert("User prefers pytest-xdist with six workers", category="preference")
    index.refresh()

    results = provider.search("pytest-xdist")
    assert results
    assert any(s["name"] == SPAN_MEMORY_RECALL for s in recorded_spans)
    assert len(fake_metrics["memory_latency"].calls) == 1


def test_register_queue_depth_gauge_reads_pending_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """register_queue_depth_gauge registers a callback reading pending depth once per queue."""
    registered: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        metrics,
        "register_gauge_source",
        lambda name, cb: registered.append((name, cb)),
    )
    instrumentation._reset_for_tests()
    queue = InMemoryJobQueue()
    queue.enqueue(Job(job_id="j1", name="extract", payload={"session_id": "s1"}))
    queue.enqueue(Job(job_id="j2", name="title", payload={"session_id": "s2"}))

    instrumentation.register_queue_depth_gauge(queue)
    instrumentation.register_queue_depth_gauge(queue)  # duplicate is a no-op

    assert len(registered) == 1
    name, cb = registered[0]
    assert name == "hachi.jobs.queue_depth"
    assert cb() == 2
    instrumentation._reset_for_tests()


def test_observability_sink_uses_envelope_and_strips_denied_keys(
    recorded_spans: list[dict[str, Any]],
) -> None:
    """ObservabilitySink stamps safe envelope fields and drops PII/denied payload keys."""
    sink = ObservabilitySink()
    ctx = TraceContext(trace_id="t-1", session_id="s-1", principal="p-1", surface="web")
    event = RuntimeEvent(
        name="tool.call.started",
        payload={
            "name": "read_file",
            "trace_id": "t-1",
            "prompt_preview": "secret user prompt",
            "api_key": "sk-secret",
            "role": "researcher",
        },
        timestamp=now_iso(),
    )
    with bind(ctx), tracing.span(SPAN_TOOL_CALL, tool="read_file"):
        sink.handle(event)

    attrs = recorded_spans[0]["attrs"]
    assert attrs["hachi.trace_id"] == "t-1"
    assert attrs["hachi.turn_id"] == "t-1"
    assert attrs["hachi.session_id"] == "s-1"
    assert attrs["hachi.surface"] == "web"
    assert attrs["tool_name"] == "read_file"
    assert attrs["role"] == "researcher"
    assert "prompt_preview" not in attrs
    assert "api_key" not in attrs


def test_parallel_delegation_propagates_otel_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """run_tasks captures parent OTel context and attaches/detaches it inside worker threads."""
    sentinel = object()
    attached: list[object] = []
    detached: list[object] = []

    monkeypatch.setattr("hachi.tools._parallel_delegation.copy_otel_context", lambda: sentinel)
    monkeypatch.setattr(
        "hachi.tools._parallel_delegation.attach_otel_context",
        lambda ctx: attached.append(ctx) or "tok",
    )
    monkeypatch.setattr(
        "hachi.tools._parallel_delegation.detach_otel_context",
        lambda tok: detached.append(tok),
    )

    results = run_tasks(
        delegate=lambda role, task, _ctx="": f"ok:{role}:{task}",
        specs=[{"role": "researcher", "task": "check logs"}],
        limit=10.0,
        max_workers=2,
        cost_tracker=None,
    )
    assert len(results) == 1
    assert results[0].status == "ok"
    assert attached == [sentinel]
    assert detached == ["tok"]
