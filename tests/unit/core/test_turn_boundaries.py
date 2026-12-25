"""Unit and loop tests for owned per-turn iteration and budget boundaries."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from hachi.core.agent import (
    ExecutionLoop,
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
from hachi.core.errors import TurnDecisionError
from hachi.core.events import BUDGET_EXCEEDED, SESSION_ITERATION_LIMIT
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
