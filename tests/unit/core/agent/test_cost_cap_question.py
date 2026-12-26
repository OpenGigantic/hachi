"""A person can let a turn go on over its own cost cap, and over no other limit."""

from __future__ import annotations

import time
from collections.abc import Callable, Generator, Iterator
from dataclasses import replace
from pathlib import Path
from threading import Timer
from typing import Any

import pytest

from hachi.core.agent import (
    DirectSpending,
    ExecutionLoop,
    SpendCapReachedError,
    SpendLimits,
    SubAgentMemory,
    SubAgentRuntime,
    ToolRegistry,
)
from hachi.core.agent import TurnContext as Context
from hachi.core.llm import (
    BaseLLMClient,
    CostTracker,
    DailyBudget,
    LLMResponse,
    Message,
    TokenUsage,
    ToolCall,
)
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from hachi.core.security import (
    AskBeforePolicy,
    PermissionDecision,
    PermissionGate,
    build_session_permissions,
    get_approval_registry,
    person_attached,
    turn_approvals,
)

SPENDS = AskBeforePolicy(spend_over_threshold=True)
NEVER_ASKS = AskBeforePolicy(spend_over_threshold=False)
REFUSED = "[BUDGET LIMIT REACHED]"
USAGE = TokenUsage(input_tokens=10_000, output_tokens=8_000)  # $0.105 on gpt-4o
SCHEMA = {
    "name": "noop",
    "description": "Does nothing.",
    "input_schema": {"type": "object", "properties": {}},
}


class _Model(BaseLLMClient):
    """Calls a tool twice and then answers. Each call costs $0.105."""

    max_tokens = 8_192

    def __init__(self, model: str = "gpt-4o", error: Exception | None = None) -> None:
        self.model = model
        self.error = error
        self.requests = 0

    def generate(self, *_messages: Any, **_request: Any) -> LLMResponse:
        self.requests += 1
        if self.error:
            raise self.error
        calls = [ToolCall(id=f"t{self.requests}", name="noop", input={})]
        if self.requests < 3:
            return LLMResponse(tool_calls=calls, usage=USAGE)
        return LLMResponse(content="done", usage=USAGE)

    def generate_stream(self, *_messages: Any, **request: Any) -> Generator[str, None, LLMResponse]:
        yield from ()
        return self.generate(**request)

    def list_models(self) -> list[str]:
        return [self.model]


class _Session:
    """A loop whose approver asks a person through the turn, as in a gateway session."""

    def __init__(
        self,
        llm: Any,
        policy: AskBeforePolicy = SPENDS,
        tool: Callable[[CostTracker], str] = lambda _tracker: "ok",
        **caps: Any,
    ) -> None:
        self.asked: list[dict[str, Any]] = []
        self.answer: Callable[[str], None] = lambda _request: None
        self.tracker = CostTracker()
        rules = PermissionGate(Path("no-such-file.og"))
        _gate, self._approver = build_session_permissions(
            rules, self._on_event, session_id="cost-cap", timeout=20.0
        )
        registry = ToolRegistry()
        registry.register(SCHEMA, lambda **_arguments: tool(self.tracker))
        self.loop = ExecutionLoop(
            llm,
            registry,
            SubAgentMemory(),
            base_system_prompt="You help.",
            cost_tracker=self.tracker,
            **caps,
        )
        self.loop.configure_ask_before(policy, self._approver)

    def _on_event(self, event: str, payload: dict[str, Any]) -> None:
        if event == "permission.requested":
            self.asked.append(payload)
            self.answer(payload["request_id"])

    def ask(self) -> str:
        """Run a turn that a person started."""
        self.loop.add_user_message("hello")
        context = Context.build(
            turn_id="turn-1", session_id="s", user_input="hello", system_prompt_base="You help."
        )
        with person_attached(), turn_approvals(self._approver) as approvals:
            return self.loop.run(turn_context=replace(context, approvals=approvals))


def _decide(action: str, after: float = 0.0) -> Callable[[str], None]:
    def answer(request_id: str) -> None:
        decision = PermissionDecision(action=action)  # type: ignore[arg-type]
        Timer(after, get_approval_registry().resolve, (request_id, decision)).start()

    return answer


@pytest.fixture(autouse=True)
def _nothing_waits() -> Iterator[None]:
    yield
    assert get_approval_registry().pending_for("cost-cap") == []


def test_a_turn_that_may_go_on_is_asked_about_once() -> None:
    session = _Session(llm := _Model(), max_cost_per_turn=0.10)
    session.answer = _decide("allow_once")

    assert session.ask() == "done"
    assert (len(session.asked), llm.requests) == (1, 3)


def test_an_approval_lasts_for_one_turn() -> None:
    session = _Session(llm := _Model(), max_cost_per_turn=0.10)
    session.answer = _decide("allow_once")
    session.ask()
    llm.requests = 0

    session.ask()

    assert len(session.asked) == 2


def test_a_denied_question_stops_the_turn_before_the_call() -> None:
    session = _Session(llm := _Model(), max_cost_per_turn=0.05)
    session.answer = _decide("deny")

    assert session.ask().startswith(REFUSED)
    assert (len(session.asked), llm.requests) == (1, 0)


def test_the_wait_for_the_answer_does_not_use_up_the_turn() -> None:
    session = _Session(_Model(), max_cost_per_turn=0.10, max_wall_seconds=1.0)
    session.answer = _decide("allow_once", after=1.5)

    assert session.ask() == "done"


def test_a_stop_ends_the_wait_for_the_answer() -> None:
    session = _Session(llm := _Model(), max_cost_per_turn=0.05)
    session.answer = lambda _request: Timer(0.2, session.loop.cancel).start()

    started = time.monotonic()
    assert session.ask() == "[CANCELLED]"
    assert time.monotonic() - started < 5
    assert llm.requests == 0


@pytest.mark.parametrize("policy", [SPENDS, NEVER_ASKS])
def test_the_cap_of_a_conversation_holds_after_an_approval(policy: AskBeforePolicy) -> None:
    # Both caps have room for the first call. The second one crosses both.
    session = _Session(llm := _Model(), policy, max_cost_per_turn=0.15, max_cost_usd=0.15)
    session.answer = _decide("allow_once")

    assert session.ask().startswith(REFUSED)
    assert (len(session.asked), llm.requests) == (0, 1)


@pytest.mark.parametrize("policy", [SPENDS, NEVER_ASKS])
def test_the_cap_of_a_day_holds_after_an_approval(policy: AskBeforePolicy) -> None:
    session = _Session(llm := _Model(), policy, max_cost_per_turn=0.10)
    session.tracker.spend_scope.daily_budget = DailyBudget(0.25, lambda: 0.0, lambda: 0.0)
    session.answer = _decide("allow_once")

    assert session.ask().startswith(f"{REFUSED} daily cost cap")
    assert llm.requests == 2


def test_a_token_cap_of_a_turn_is_never_asked_about() -> None:
    session = _Session(llm := _Model(), max_tokens_per_turn=5_000)
    session.answer = _decide("allow_once")

    assert session.ask().startswith(REFUSED)
    assert (session.asked, llm.requests) == ([], 0)


def test_a_sub_agent_stops_at_the_cap_because_it_has_nobody_to_ask() -> None:
    llm = _Model()
    runtime = SubAgentRuntime(
        role="analyst",
        task="Summarize the report.",
        llm_client=llm,
        cost_tracker=CostTracker(),
        max_cost_per_turn=0.05,
    )

    assert runtime.run().summary.startswith(REFUSED)
    assert llm.requests == 0


def test_an_expensive_fallback_is_not_the_price_of_the_next_call() -> None:
    """After a failover the client carries the fallback's name, but asks the first model again."""
    policy = RetryPolicy(max_attempts=1)
    first, second = _Model("gpt-4o-mini"), _Model("gpt-4o")
    chain = ResilientClient(
        first,
        policy,
        HealthRecorder("first", policy),
        [(second, HealthRecorder("second", policy))],
    )
    first.error = ConnectionError("down")
    chain.generate([])
    first.error = None
    spent_before = second.requests

    # Room for a call to gpt-4o-mini, and not for one to gpt-4o.
    session = _Session(chain, NEVER_ASKS, max_cost_usd=0.05)
    session.ask()

    assert chain.model == "gpt-4o-mini"
    assert (first.requests > 1, second.requests) == (True, spent_before)


def test_nobody_is_asked_about_a_call_of_a_tool_that_another_cap_refuses_anyway() -> None:
    """The turn's cap is reached, and the call would cross the cap of the conversation too."""
    limits = SpendLimits(session_cost_usd=0.15, turn_cost_usd=0.10)
    refusals: list[str] = []
    second_model = _Model()

    def look(tracker: CostTracker) -> str:
        spending, request = DirectSpending(tracker, limits), [Message(role="user", content="?")]
        try:
            spending.generate(second_model, request, "", purpose="a look", feature="vision")
        except SpendCapReachedError as exc:
            refusals.append(str(exc))
        return "looked"

    session = _Session(_Model(), tool=look)
    session.answer = _decide("allow_once")
    session.ask()

    assert (session.asked, second_model.requests) == ([], 0)
    assert "limits.max_session_cost_usd" in refusals[0]
