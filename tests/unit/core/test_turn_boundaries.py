"""Unit and loop tests for owned per-turn iteration and budget boundaries."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from hachi.core.agent import (
    ExecutionLoop,
    InterruptAction,
    IterationAction,
    PostModelBudgetAction,
    PreModelBudgetAction,
    PythonTurnBoundaries,
    SubAgentMemory,
    ToolRegistry,
    TurnBoundaryLimits,
    TurnDecisionRuntime,
    choose_model_response_action,
)
from hachi.core.agent._turn_boundaries import evaluate_interrupt
from hachi.core.errors import TurnDecisionError
from hachi.core.events import BUDGET_EXCEEDED, SESSION_ITERATION_LIMIT, SESSION_TIME_LIMIT
from hachi.core.llm import LLMResponse, TokenUsage, ToolCall
from hachi.core.llm._cost import CostSnapshot, CostTracker
from hachi.core.security import AskBeforePolicy, HandlerApprover, PermissionDecision


class _ScriptedClient:
    model = "scripted-test"
    max_tokens = 200

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def generate_stream(self, **_kwargs: Any):
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        resp = self._responses[idx]
        if resp.content:
            yield resp.content
        return resp


def _make_snapshot(
    *,
    total_tokens: int,
    cache_read_tokens: int = 0,
    cost_usd: float = 0.0,
) -> CostSnapshot:
    return CostSnapshot(
        input_tokens=total_tokens,
        output_tokens=0,
        cache_read_tokens=cache_read_tokens,
        cache_creation_tokens=0,
        total_tokens=total_tokens,
        estimated_cost_usd=cost_usd,
        call_count=1,
    )


def test_python_turn_boundaries_enforce_iteration_and_budget_precedence() -> None:
    """Owned per-turn state checks iteration, session caps, BB-116 ceiling, and turn deltas."""
    limits = TurnBoundaryLimits(
        max_iterations=2,
        max_tokens=1_000,
        max_cost_usd=1.0,
        token_safety_ceiling=500,
        max_tokens_per_turn=300,
        max_cost_per_turn=0.25,
        turn_tokens_start=100,
        turn_cost_start=0.125,
    )
    state = PythonTurnBoundaries(limits)
    assert state.iterations == 0
    assert state.begin_iteration() is IterationAction.CONTINUE
    assert state.iterations == 1
    assert state.begin_iteration() is IterationAction.CONTINUE
    assert state.iterations == 2
    assert state.begin_iteration() is IterationAction.STOP_ITERATION_LIMIT

    assert (
        state.check_pre_model_budget(
            has_cost_tracker=True,
            total_tokens=1_000,
            cache_read_tokens=0,
            estimated_cost_usd=5.0,
            next_call_max_tokens=0,
        )
        is PreModelBudgetAction.STOP_SESSION_TOKENS
    )
    assert (
        state.check_pre_model_budget(
            has_cost_tracker=True,
            total_tokens=999,
            cache_read_tokens=0,
            estimated_cost_usd=1.0,
            next_call_max_tokens=0,
        )
        is PreModelBudgetAction.STOP_SESSION_COST
    )
    assert (
        state.check_pre_model_budget(
            has_cost_tracker=True,
            total_tokens=900,
            cache_read_tokens=600,
            estimated_cost_usd=0.2,
            next_call_max_tokens=100,
        )
        is PreModelBudgetAction.CONTINUE
    )
    assert (
        state.check_pre_model_budget(
            has_cost_tracker=True,
            total_tokens=900,
            cache_read_tokens=600,
            estimated_cost_usd=0.2,
            next_call_max_tokens=200,
        )
        is PreModelBudgetAction.STOP_SAFETY_CEILING
    )
    assert (
        state.check_post_model_budget(
            has_cost_tracker=True,
            total_tokens=400,
            estimated_cost_usd=1.0,
        )
        is PostModelBudgetAction.STOP_TURN_TOKENS
    )
    assert (
        state.check_post_model_budget(
            has_cost_tracker=True,
            total_tokens=399,
            estimated_cost_usd=0.375,
        )
        is PostModelBudgetAction.CONFIRM_TURN_COST
    )


def test_execution_loop_creates_fresh_owned_boundary_state_per_turn() -> None:
    """Each ExecutionLoop.run() receives its own fresh TurnBoundaries instance."""
    created: list[TurnBoundaryLimits] = []

    def _factory(limits: TurnBoundaryLimits) -> PythonTurnBoundaries:
        created.append(limits)
        return PythonTurnBoundaries(limits)

    client = _ScriptedClient([LLMResponse(content="first"), LLMResponse(content="second")])
    loop = ExecutionLoop(
        llm_client=client,
        registry=ToolRegistry(),
        memory=SubAgentMemory(),
    )
    loop.configure_turn_decision(
        TurnDecisionRuntime(
            backend="python",
            choose_action=choose_model_response_action,
            create_turn_boundaries=_factory,
        )
    )

    assert loop.run(max_iterations=3) == "first"
    assert loop.run(max_iterations=5) == "second"
    assert [lim.max_iterations for lim in created] == [3, 5]


def test_execution_loop_host_owns_spend_confirmation_policy() -> None:
    """CONFIRM_TURN_COST delegates to AskBeforeGuard so host denial still blocks the turn."""
    events: list[tuple[str, dict[str, Any]]] = []
    tracker = MagicMock(spec=CostTracker)
    # 1st snapshot: baseline at run() start; 2nd: pre-model; 3rd: post-model usage event;
    # 4th: post-model budget check ($0.50 delta >= $0.25 cap).
    tracker.snapshot.side_effect = [
        _make_snapshot(total_tokens=0, cost_usd=0.0),
        _make_snapshot(total_tokens=0, cost_usd=0.0),
        _make_snapshot(total_tokens=50, cost_usd=0.50),
        _make_snapshot(total_tokens=50, cost_usd=0.50),
    ]
    tracker.cache_metrics.return_value = {}

    client = _ScriptedClient(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="tc-1", name="noop", input={})],
                usage=TokenUsage(input_tokens=50, output_tokens=0),
            )
        ]
    )
    tool_ran = False
    registry = ToolRegistry()

    def _noop() -> str:
        nonlocal tool_ran
        tool_ran = True
        return "ok"

    registry.register(
        {"name": "noop", "description": "noop", "input_schema": {"type": "object"}},
        _noop,
    )

    loop = ExecutionLoop(
        llm_client=client,
        registry=registry,
        memory=SubAgentMemory(),
        on_event=lambda name, data: events.append((name, data)),
        cost_tracker=tracker,
        max_cost_per_turn=0.25,
    )
    approval_requests: list[object] = []

    def _deny(req: object) -> PermissionDecision:
        approval_requests.append(req)
        return PermissionDecision.DENY

    approver = HandlerApprover(_deny, lambda *_args: None)
    loop.configure_ask_before(AskBeforePolicy(spend_over_threshold=True), approver)

    result = loop.run(max_iterations=3)

    assert "[BUDGET LIMIT REACHED]" in result
    assert not tool_ran
    assert any(name == BUDGET_EXCEEDED for name, _ in events)
    assert len(approval_requests) == 1


def test_execution_loop_iteration_limit_emits_event_and_does_not_call_model_extra_time() -> None:
    """Stopping at max_iterations emits SESSION_ITERATION_LIMIT after exact call count."""
    events: list[tuple[str, dict[str, Any]]] = []
    registry = ToolRegistry()
    registry.register(
        {"name": "ping", "description": "ping", "input_schema": {"type": "object"}},
        lambda: "pong",
    )
    client = _ScriptedClient(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="tc-1", name="ping", input={})],
            ),
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="tc-2", name="ping", input={})],
            ),
        ]
    )
    loop = ExecutionLoop(
        llm_client=client,
        registry=registry,
        memory=SubAgentMemory(),
        on_event=lambda name, data: events.append((name, data)),
    )

    result = loop.run(max_iterations=2)

    assert client.calls == 2
    assert "2-iteration" in result
    assert any(name == SESSION_ITERATION_LIMIT for name, _ in events)


def test_mid_turn_boundary_error_stops_without_replaying_model() -> None:
    """A TurnDecisionError during post-model budget check does not replay or fall back."""

    class _FailingPostBudget(PythonTurnBoundaries):
        def check_post_model_budget(
            self,
            *,
            has_cost_tracker: bool,
            total_tokens: int,
            estimated_cost_usd: float,
        ) -> PostModelBudgetAction:
            raise TurnDecisionError("native post-model failure", context={"backend": "native"})

    client = _ScriptedClient([LLMResponse(content="should not return")])
    loop = ExecutionLoop(
        llm_client=client,
        registry=ToolRegistry(),
        memory=SubAgentMemory(),
    )
    loop.configure_turn_decision(
        TurnDecisionRuntime(
            backend="native",
            choose_action=choose_model_response_action,
            create_turn_boundaries=_FailingPostBudget,
        )
    )

    with pytest.raises(TurnDecisionError, match="native post-model failure"):
        loop.run(max_iterations=3)

    assert client.calls == 1


def test_python_turn_boundaries_interrupt_precedence_and_clock_short_circuit() -> None:
    """Cancellation overrides wall-clock deadlines, and disabled deadlines skip clock reads."""
    with_deadline = PythonTurnBoundaries(TurnBoundaryLimits(max_iterations=3, wall_deadline=100.0))
    assert (
        with_deadline.check_interrupt(cancelled=False, now_monotonic=99.9)
        is InterruptAction.CONTINUE
    )
    assert (
        with_deadline.check_interrupt(cancelled=False, now_monotonic=100.0)
        is InterruptAction.STOP_TIME_LIMIT
    )
    assert (
        with_deadline.check_interrupt(cancelled=True, now_monotonic=150.0)
        is InterruptAction.STOP_CANCELLED
    )
    assert (
        with_deadline.check_interrupt(cancelled=False, now_monotonic=float("nan"))
        is InterruptAction.CONTINUE
    )

    clock_calls = 0

    def _clock() -> float:
        nonlocal clock_calls
        clock_calls += 1
        return 100.0

    no_deadline = PythonTurnBoundaries(TurnBoundaryLimits(max_iterations=3, wall_deadline=None))
    assert (
        evaluate_interrupt(no_deadline, cancelled=False, has_wall_deadline=False, clock=_clock)
        is InterruptAction.CONTINUE
    )
    assert (
        evaluate_interrupt(with_deadline, cancelled=True, has_wall_deadline=True, clock=_clock)
        is InterruptAction.STOP_CANCELLED
    )
    assert clock_calls == 0

    assert (
        evaluate_interrupt(with_deadline, cancelled=False, has_wall_deadline=True, clock=_clock)
        is InterruptAction.STOP_TIME_LIMIT
    )
    assert clock_calls == 1


def test_execution_loop_iteration_boundary_cancel_beats_wall_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At an iteration boundary, cancellation wins even when the deadline also expired."""
    events: list[tuple[str, dict[str, Any]]] = []
    # 1st read: turn start (deadline = 10 + 5 = 15); 2nd read (iter 1): 11; 3rd (iter 2): 20.
    times = iter([10.0, 11.0, 20.0])
    monkeypatch.setattr("hachi.core.agent._loop.time.monotonic", lambda: next(times, 20.0))

    registry = ToolRegistry()

    def _cancel_tool() -> str:
        loop.cancel()
        return "done"

    registry.register(
        {"name": "trigger", "description": "trigger", "input_schema": {"type": "object"}},
        _cancel_tool,
    )
    client = _ScriptedClient(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="tc-1", name="trigger", input={})],
            ),
            LLMResponse(content="never reached"),
        ]
    )
    loop = ExecutionLoop(
        llm_client=client,
        registry=registry,
        memory=SubAgentMemory(),
        on_event=lambda name, data: events.append((name, data)),
        max_wall_seconds=5.0,
    )

    result = loop.run(max_iterations=5)

    assert result == "[CANCELLED]"
    assert client.calls == 1
    assert any(
        name == "session_cancelled" and data.get("status") == "user_cancel" for name, data in events
    )
    assert not any(name == SESSION_TIME_LIMIT for name, _ in events)


def test_execution_loop_iteration_boundary_wall_deadline_stops_before_second_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When wall-clock expires between iterations, the loop stops before calling the model again."""
    events: list[tuple[str, dict[str, Any]]] = []
    # Turn start: 10.0 (deadline 15.0); iter 1 check: 11.0; iter 2 check: 16.0 (expired).
    times = iter([10.0, 11.0, 16.0])
    monkeypatch.setattr("hachi.core.agent._loop.time.monotonic", lambda: next(times, 16.0))

    registry = ToolRegistry()
    registry.register(
        {"name": "ping", "description": "ping", "input_schema": {"type": "object"}},
        lambda: "pong",
    )
    client = _ScriptedClient(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="tc-1", name="ping", input={})],
            ),
            LLMResponse(content="never reached"),
        ]
    )
    loop = ExecutionLoop(
        llm_client=client,
        registry=registry,
        memory=SubAgentMemory(),
        on_event=lambda name, data: events.append((name, data)),
        max_wall_seconds=5.0,
    )

    result = loop.run(max_iterations=5)

    assert "[TIME LIMIT REACHED]" in result
    assert client.calls == 1
    assert any(
        name == SESSION_TIME_LIMIT and data.get("status") == "time_limit" for name, data in events
    )


def test_execution_loop_mid_stream_deadline_and_cancel_preserve_partial_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mid-stream interrupt checks stop after the offending chunk and keep streamed text."""

    class _ChunkedClient:
        model = "chunked-test"

        def __init__(self, chunks: list[str], on_chunk: Any = None) -> None:
            self._chunks = chunks
            self._on_chunk = on_chunk
            self.calls = 0

        def generate_stream(self, **_kwargs: Any):
            self.calls += 1
            for idx, chunk in enumerate(self._chunks):
                if self._on_chunk is not None:
                    self._on_chunk(idx)
                yield chunk
            return LLMResponse(content="".join(self._chunks))

    # Case 1: mid-stream wall-clock deadline after chunk 1 ("hello ").
    # Reads: turn start=10 (deadline=15), iter1=11, after chunk 0=12, after chunk 1=15.
    times = iter([10.0, 11.0, 12.0, 15.0])
    monkeypatch.setattr("hachi.core.agent._loop.time.monotonic", lambda: next(times, 15.0))
    events_timeout: list[tuple[str, dict[str, Any]]] = []
    client_timeout = _ChunkedClient(["hello ", "world", "!"])
    loop_timeout = ExecutionLoop(
        llm_client=client_timeout,
        registry=ToolRegistry(),
        memory=SubAgentMemory(),
        on_event=lambda name, data: events_timeout.append((name, data)),
        max_wall_seconds=5.0,
    )
    timeout_result = loop_timeout.run(max_iterations=3)
    assert "[TIME LIMIT REACHED]" in timeout_result
    assert "Partial: hello world" in timeout_result
    assert "!" not in timeout_result
    assert client_timeout.calls == 1
    assert any(
        name == SESSION_TIME_LIMIT and data.get("partial_text") == "hello world"
        for name, data in events_timeout
    )

    # Case 2: mid-stream cancel overrides simultaneous deadline expiry.
    times_cancel = iter([10.0, 11.0, 20.0])
    monkeypatch.setattr("hachi.core.agent._loop.time.monotonic", lambda: next(times_cancel, 20.0))
    events_cancel: list[tuple[str, dict[str, Any]]] = []

    def _cancel_on_first(idx: int) -> None:
        if idx == 0:
            loop_cancel.cancel()

    client_cancel = _ChunkedClient(["alpha", "beta"], on_chunk=_cancel_on_first)
    loop_cancel = ExecutionLoop(
        llm_client=client_cancel,
        registry=ToolRegistry(),
        memory=SubAgentMemory(),
        on_event=lambda name, data: events_cancel.append((name, data)),
        max_wall_seconds=5.0,
    )
    cancel_result = loop_cancel.run(max_iterations=3)
    assert cancel_result == "[CANCELLED] alpha"
    assert client_cancel.calls == 1
    assert any(
        name == "session_cancelled" and data.get("partial_text") == "alpha"
        for name, data in events_cancel
    )


def test_mid_stream_interrupt_decision_error_propagates_without_retry() -> None:
    """A TurnDecisionError from check_interrupt during streaming must not retry the model call."""

    class _FailingStreamInterrupt(PythonTurnBoundaries):
        def __init__(self, limits: TurnBoundaryLimits) -> None:
            super().__init__(limits)
            self._checks = 0

        def check_interrupt(self, *, cancelled: bool, now_monotonic: float) -> InterruptAction:
            self._checks += 1
            if self._checks >= 2:
                raise TurnDecisionError("native interrupt failure", context={"backend": "native"})
            return super().check_interrupt(cancelled=cancelled, now_monotonic=now_monotonic)

    client = _ScriptedClient([LLMResponse(content="chunk")])
    loop = ExecutionLoop(
        llm_client=client,
        registry=ToolRegistry(),
        memory=SubAgentMemory(),
    )
    loop.configure_turn_decision(
        TurnDecisionRuntime(
            backend="native",
            choose_action=choose_model_response_action,
            create_turn_boundaries=_FailingStreamInterrupt,
        )
    )

    with pytest.raises(TurnDecisionError, match="native interrupt failure"):
        loop.run(max_iterations=3)

    assert client.calls == 1
