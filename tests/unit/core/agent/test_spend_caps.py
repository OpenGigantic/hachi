"""The execution loop refuses a model call that could cross a spending cap (BB-1348).

A fake paid model counts the requests it receives, so each test can tell a call that
was refused from one that was sent and paid for.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Generator
from typing import Any

import pytest

from hachi.core.agent import (
    ExecutionLoop,
    SubAgentMemory,
    SubAgentRuntime,
    ToolRegistry,
    TurnContext,
)
from hachi.core.events import BUDGET_EXCEEDED
from hachi.core.llm import (
    CostTracker,
    DailyBudget,
    LLMNotConfiguredError,
    LLMResponse,
    Message,
    TokenUsage,
    ToolCall,
    UnconfiguredLLMClient,
)
from hachi.core.memory import MemoryManager
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy

PRICED = "gpt-4o"  # $2.50 per million input tokens and $10 per million output tokens
UNPRICED = "sarvam-105b"
REFUSED = "[BUDGET LIMIT REACHED]"
CALL_USAGE = TokenUsage(input_tokens=10_000, output_tokens=8_000)  # $0.105 on gpt-4o


class _PaidModel:
    """Replies from a script, repeating the last reply, and counts the requests it gets."""

    max_tokens = 8_192

    def __init__(
        self,
        *replies: LLMResponse,
        model: str = PRICED,
        base_url: str = "https://api.example.com/v1",
    ) -> None:
        self.model = model
        self.base_url = base_url
        self.requests = 0
        self._replies = replies or (_answer(),)

    def generate(self, **_request: Any) -> LLMResponse:
        reply = self._replies[min(self.requests, len(self._replies) - 1)]
        self.requests += 1
        return reply

    def generate_stream(self, **request: Any) -> Generator[str, None, LLMResponse]:
        yield from ()
        return self.generate(**request)


class _PaidModelWithoutLimit(_PaidModel):
    """A client that doesn't say how many tokens it may generate."""

    max_tokens = None  # type: ignore[assignment]  # what a client without the attribute reads as


def _answer(text: str = "the answer") -> LLMResponse:
    return LLMResponse(content=text, usage=CALL_USAGE)


def _tool_call() -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(id="t1", name="noop", input={})], usage=CALL_USAGE)


class _Harness:
    """A loop around a fake model, with the events it emitted and the tools it ran."""

    def __init__(self, llm: Any, *, tracker: CostTracker | None = None, **caps: Any) -> None:
        self.llm = llm
        self.tracker = tracker or CostTracker()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.tool_runs = 0
        registry = ToolRegistry()
        registry.register(_NOOP_SCHEMA, self._noop)
        self.loop = ExecutionLoop(
            llm,
            registry,
            SubAgentMemory(),
            base_system_prompt="You help.",
            on_event=lambda name, payload: self.events.append((name, payload)),
            cost_tracker=self.tracker,
            **caps,
        )

    def _noop(self, **_arguments: Any) -> str:
        self.tool_runs += 1
        return "ok"

    def ask(self, text: str = "hello") -> str:
        self.loop.add_user_message(text)
        return self.loop.run()

    def payloads(self, event: str) -> list[dict[str, Any]]:
        return [payload for name, payload in self.events if name == event]


_NOOP_SCHEMA = {
    "name": "noop",
    "description": "Does nothing.",
    "input_schema": {"type": "object", "properties": {}},
}


@pytest.mark.parametrize(
    ("caps", "setting"),
    [
        ({"max_cost_usd": 0.01}, "limits.max_session_cost_usd"),
        ({"max_cost_per_turn": 0.01}, "limits.max_turn_cost_usd"),
        ({"max_tokens": 5_000}, "limits.max_session_tokens"),
        ({"max_tokens_per_turn": 5_000}, "limits.max_turn_tokens"),
    ],
)
def test_a_call_that_could_cross_a_cap_is_never_sent(caps: dict[str, Any], setting: str) -> None:
    """BB-1348: the first call used to be sent and paid for, whatever the cap."""
    session = _Harness(_PaidModel(), **caps)

    reply = session.ask()

    assert session.llm.requests == 0
    assert reply.startswith(REFUSED)
    assert setting in reply
    [refusal] = session.payloads(BUDGET_EXCEEDED)
    assert refusal["reason"] in reply


def test_a_refusal_states_the_cap_the_spend_the_estimate_and_the_fix() -> None:
    """BB-1348: a small cap with a large max_tokens refuses every call, so say why."""
    tracker = CostTracker()
    tracker.record(PRICED, CALL_USAGE)
    session = _Harness(_PaidModel(), tracker=tracker, max_cost_usd=0.15)

    reply = session.ask()

    assert session.llm.requests == 0
    assert "session cost cap" in reply
    assert "$0.15" in reply  # the cap
    assert "$0.1050" in reply  # already spent
    assert "$0.0837" in reply  # 8,192 output tokens, a short prompt, and a tool
    assert "limits.max_session_cost_usd" in reply
    assert "agent.max_tokens" in reply


def test_a_turn_stops_before_the_call_that_could_cross_its_cap() -> None:
    """BB-1348: calls run while they fit, and the first one that might not is refused."""
    # Up to $0.084 more fits under $0.25 after one $0.105 call, and not after two.
    session = _Harness(_PaidModel(_tool_call()), max_cost_usd=0.25)

    reply = session.ask()

    assert session.llm.requests == 2
    assert reply.startswith(REFUSED)
    assert session.tracker.snapshot().estimated_cost_usd <= 0.25


def test_the_prompt_counts_toward_the_estimate() -> None:
    """BB-1348: a long prompt can cross a cap that the output alone would not."""
    session = _Harness(_PaidModel(), max_tokens=10_000)

    assert session.ask("word " * 2_000).startswith(REFUSED)  # about 4,000 tokens of input
    assert session.llm.requests == 0


@pytest.mark.parametrize(("words", "requests"), [(10_000, 1), (60_000, 0)])
def test_the_estimate_uses_the_price_of_a_long_prompt(words: int, requests: int) -> None:
    """BB-1367: Haiku 5.5 costs five times as much for a prompt over 100,000 tokens."""
    session = _Harness(_PaidModel(model="claude-haiku-5-5"), max_cost_usd=0.03)

    session.ask("word " * words)  # about 20,000 and 120,000 tokens of input

    assert session.llm.requests == requests


def test_tool_schemas_count_toward_the_estimate() -> None:
    """BB-1348: tool definitions are input tokens too."""
    session = _Harness(_PaidModel(), max_tokens=10_000)
    session.loop.registry.register(
        {**_NOOP_SCHEMA, "name": "long", "description": "word " * 2_000}, lambda: "ok"
    )

    assert session.ask().startswith(REFUSED)
    assert session.llm.requests == 0


def _ask_with_long_text(text: str, *, billed: int, spare: int) -> _Harness:
    """Ask with *text* as both the prompt and a tool description, under a token cap.

    Args:
        text: The text that makes up almost all of the request.
        billed: How many input tokens the provider would bill for the two copies.
        spare: How far the cap is above the real worst case. Negative means it is crossed.
    """
    session = _Harness(_PaidModel(), max_tokens=billed + _PaidModel.max_tokens + spare)
    session.loop.registry.register(
        {**_NOOP_SCHEMA, "name": "long", "description": text}, lambda: "ok"
    )
    session.ask(text)
    return session


# Real claude-haiku-5-5 calls billed 1.52 tokens for every 4 characters of prompt and
# tool schema. A token can be as short as one character in Devanagari.
_ENGLISH = "Read the report, then list each open question. " * 400
_HINDI = "रिपोर्ट पढ़ें और हर खुले सवाल की सूची बनाएं। " * 200


@pytest.mark.parametrize(
    ("text", "billed"),
    [(_ENGLISH, round(2 * len(_ENGLISH) / 4 * 1.52)), (_HINDI, 2 * len(_HINDI))],
    ids=["english", "hindi"],
)
def test_the_estimate_is_not_below_what_the_provider_bills(text: str, billed: int) -> None:
    """BB-1348: four characters per token was a third too low, so calls crossed the cap."""
    assert _ask_with_long_text(text, billed=billed, spare=-1).llm.requests == 0
    # Being careful must not refuse calls that fit with room to spare.
    assert _ask_with_long_text(text, billed=billed, spare=billed // 2).llm.requests == 1


def test_a_request_with_tools_counts_the_prompt_the_provider_adds_for_them() -> None:
    """BB-1348: Claude adds up to 675 tokens, more than a sub-agent's whole short prompt."""
    session = _Harness(_PaidModel(), max_tokens=_PaidModel.max_tokens + 675)

    assert session.ask().startswith(REFUSED)
    assert session.llm.requests == 0


_PNG = "A" * 1_000_000
_IMAGE_BLOCKS = [
    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": _PNG}},
    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_PNG}"}},
]


@pytest.mark.parametrize("image", _IMAGE_BLOCKS, ids=["anthropic", "openai"])
def test_an_image_counts_as_an_image_and_not_as_its_text(image: dict[str, Any]) -> None:
    """BB-1348: base64 data would price one screenshot at hundreds of thousands of tokens."""
    largest_image = 4_784  # what Claude bills for a full-size screenshot

    def ask_with_screenshot(cap: int) -> _Harness:
        session = _Harness(_PaidModel(), max_tokens=cap)
        screenshot = {"type": "tool_result", "content": [image]}
        session.loop.memory.add_message(Message(role="user", content=[screenshot]))
        session.ask()
        return session

    assert ask_with_screenshot(_PaidModel.max_tokens + largest_image).llm.requests == 0
    assert ask_with_screenshot(30_000).llm.requests == 1


def test_a_finished_answer_is_returned_after_it_reaches_the_turn_cap() -> None:
    """BB-1348: the answer was paid for and then thrown away."""
    session = _Harness(_PaidModelWithoutLimit(), max_cost_per_turn=0.05)

    assert session.ask() == "the answer"
    assert session.payloads(BUDGET_EXCEEDED) == []


def test_a_cap_reached_by_a_returned_answer_stops_the_next_call() -> None:
    """BB-1348: returning the answer must not weaken the cap."""
    session = _Harness(_PaidModelWithoutLimit(), max_cost_usd=0.05)

    assert session.ask() == "the answer"
    assert session.ask().startswith(REFUSED)
    assert session.llm.requests == 1


def test_tools_do_not_run_once_the_turn_cap_is_reached() -> None:
    session = _Harness(_PaidModelWithoutLimit(_tool_call()), max_cost_per_turn=0.05)

    assert session.ask().startswith(REFUSED)
    assert session.llm.requests == 1
    assert session.tool_runs == 0


def test_a_client_without_an_output_limit_still_answers() -> None:
    session = _Harness(_PaidModelWithoutLimit(), max_cost_usd=1.0, max_tokens=50_000)

    assert session.ask() == "the answer"


def test_a_missing_provider_is_reported_instead_of_a_cap() -> None:
    """The setup message is what helps, and no request can be sent anyway."""
    session = _Harness(UnconfiguredLLMClient(), max_cost_usd=0.01, max_tokens=1)

    with pytest.raises(LLMNotConfiguredError):
        session.ask()
    assert session.payloads("budget.unenforced") == []


def test_a_routed_client_reports_its_output_limit() -> None:
    """BB-1348: the router's wrapper hid max_tokens, so routed calls were estimated at zero."""
    model = _PaidModel()
    routed = ResilientClient(
        inner=model,  # type: ignore[arg-type]  # a fake with the methods the wrapper calls
        policy=RetryPolicy(),
        recorder=HealthRecorder("openai", RetryPolicy()),
    )
    session = _Harness(routed, max_cost_usd=0.01)

    assert session.ask().startswith(REFUSED)
    assert model.requests == 0


@pytest.mark.parametrize(
    ("spent", "caps"),
    [
        (TokenUsage(output_tokens=2_000_000), {}),  # the ceiling that always applies
        (CALL_USAGE, {"max_cost_usd": 0.10}),
        (CALL_USAGE, {"max_tokens": 18_000}),
    ],
)
def test_nothing_is_summarized_once_no_call_may_run(
    spent: TokenUsage, caps: dict[str, Any]
) -> None:
    """Shortening a long history calls the model too, so it must wait for the caps."""
    tracker = CostTracker()
    llm = _PaidModel()
    memory = MemoryManager(llm_client=llm, max_active_messages=10_000)
    turns = ["user", "assistant"] * 6 + ["user"]
    memory.seed_history([Message(role=role, content="word " * 4_000) for role in turns])
    loop = ExecutionLoop(
        llm, ToolRegistry(), memory, base_system_prompt="Hi", cost_tracker=tracker, **caps
    )
    tracker.record(PRICED, spent)

    assert loop.run().startswith(REFUSED)
    assert llm.requests == 0


# --- The daily cap ----------------------------------------------------------------------


def _tracker_with_daily_cap(limit_usd: float, read_ledger: Callable[[], float]) -> CostTracker:
    tracker = CostTracker()
    tracker.spend_scope.daily_budget = DailyBudget(
        limit_usd=limit_usd, read_ledger=read_ledger, read_recorded=lambda: 0.0
    )
    return tracker


def test_the_daily_cap_adds_the_ledger_and_what_this_session_has_not_recorded() -> None:
    """BB-1348: up to $0.084 fits under $0.30 after $0.20, and not after another $0.105."""
    tracker = _tracker_with_daily_cap(0.30, lambda: 0.20)
    session = _Harness(_PaidModel(), tracker=tracker)

    assert session.ask() == "the answer"
    assert session.ask().startswith(f"{REFUSED} daily cost cap of $0.30: $0.3050 used")
    assert session.llm.requests == 1


def test_a_ledger_that_cannot_be_read_does_not_stop_the_turn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def locked() -> float:
        raise sqlite3.OperationalError("database is locked")

    session = _Harness(_PaidModel(), tracker=_tracker_with_daily_cap(0.15, locked))

    assert session.ask() == "the answer"
    assert "Could not read today's spend" in caplog.text
    assert session.ask().startswith(REFUSED)  # this session's own $0.105 still counts


# --- Models without a known price -------------------------------------------------------


@pytest.mark.parametrize("cap", ["max_cost_usd", "max_cost_per_turn"])
def test_an_unpriced_model_warns_once_that_its_dollar_cap_cannot_work(
    cap: str, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-1348: every call ran and nothing said the dollar cap was inactive."""
    session = _Harness(_PaidModel(model=UNPRICED), **{cap: 0.01})

    with caplog.at_level(logging.WARNING, logger="hachi.core.agent"):
        assert session.ask() == "the answer"
        assert session.ask() == "the answer"

    [warning] = session.payloads("budget.unenforced")
    assert UNPRICED in warning["message"]
    assert "limits.max_session_tokens" in warning["message"]
    assert "limits.max_turn_tokens" in warning["message"]
    assert [r.getMessage() for r in caplog.records].count(warning["message"]) == 1


def test_a_token_cap_stops_an_unpriced_model() -> None:
    session = _Harness(_PaidModel(model=UNPRICED), max_cost_usd=0.01, max_tokens=5_000)

    assert session.ask().startswith(REFUSED)
    assert session.llm.requests == 0


@pytest.mark.parametrize(
    "base_url",
    [
        "http://127.0.0.1:11434/v1",
        "http://localhost:8000/v1",
        "http://[::1]:8000/v1",
        "http://192.168.1.20:8000/v1",
        "http://gpu-box:11434/v1",
        "gpu-box:11434",
    ],
)
def test_a_local_model_does_not_warn_about_a_dollar_cap(base_url: str) -> None:
    session = _Harness(_PaidModel(model="llama3.1", base_url=base_url), max_cost_usd=0.01)

    assert session.ask() == "the answer"
    assert session.payloads("budget.unenforced") == []


@pytest.mark.parametrize(
    ("model", "caps"), [(UNPRICED, {"max_tokens": 90_000}), (PRICED, {"max_cost_usd": 5.0})]
)
def test_an_enforceable_cap_does_not_warn(model: str, caps: dict[str, Any]) -> None:
    session = _Harness(_PaidModel(model=model), **caps)

    assert session.ask() == "the answer"
    assert session.payloads("budget.unenforced") == []


# --- Sub-agents -------------------------------------------------------------------------


def _delegate(llm: _PaidModel, tracker: CostTracker, **caps: Any) -> str:
    runtime = SubAgentRuntime(
        role="analyst",
        task="Summarize the report.",
        llm_client=llm,  # type: ignore[arg-type]  # a fake with the methods the loop calls
        cost_tracker=tracker,
        **caps,
    )
    return runtime.run().summary


@pytest.mark.parametrize(
    "caps",
    [
        {"max_cost_usd": 0.01},
        {"max_cost_per_turn": 0.01},
        {"max_tokens": 5_000},
        {"max_tokens_per_turn": 5_000},
    ],
)
def test_a_sub_agent_refuses_a_call_that_could_cross_an_inherited_cap(
    caps: dict[str, Any],
) -> None:
    llm = _PaidModel()

    assert _delegate(llm, CostTracker(), **caps).startswith(REFUSED)
    assert llm.requests == 0


def test_a_sub_agent_refuses_a_call_that_could_cross_the_daily_cap() -> None:
    """BB-1348: the daily cap was checked between turns, so no sub-agent ever saw it."""
    llm = _PaidModel()

    reply = _delegate(llm, _tracker_with_daily_cap(0.30, lambda: 0.29))

    assert reply.startswith(f"{REFUSED} daily cost cap")
    assert llm.requests == 0


def _run_turn(session: _Harness, turn_id: str) -> str:
    """Run a turn the way a session does, with a turn context."""
    session.loop.add_user_message("hello")
    context = TurnContext.build(
        turn_id=turn_id, session_id="s", user_input="hello", system_prompt_base="You help."
    )
    return session.loop.run(turn_context=context)


def _turn_that_delegates(run_sub_agent: Callable[[CostTracker], str], **caps: Any) -> str:
    """Run a session turn whose one paid call delegates, and return the sub-agent's reply."""
    session = _Harness(_PaidModel(_tool_call(), _answer()), **caps)
    replies: list[str] = []

    def delegate(**_arguments: Any) -> str:
        replies.append(run_sub_agent(session.tracker))
        return replies[-1]

    session.loop.registry.update_handler("noop", delegate)
    _run_turn(session, "turn-1")
    return replies[0]


def test_a_sub_agent_spends_from_its_parents_turn() -> None:
    """BB-1348: each sub-agent used to get a whole turn cap of its own."""
    # The turn has spent $0.105 of $0.15 when it delegates, so $0.084 more doesn't fit.
    llm = _PaidModel()

    reply = _turn_that_delegates(
        lambda tracker: _delegate(llm, tracker, max_cost_per_turn=0.15), max_cost_per_turn=0.15
    )

    assert reply.startswith(REFUSED)
    assert llm.requests == 0


def test_a_sub_agent_that_outlives_its_turn_keeps_that_turns_start() -> None:
    """A parallel sub-agent can time out and still be running when the next turn starts."""
    tracker = CostTracker()

    class _SlowModel(_PaidModel):
        def generate(self, **request: Any) -> LLMResponse:
            if self.requests == 0:
                _run_turn(_Harness(_PaidModel(), tracker=tracker), "turn-2")
            return super().generate(**request)

    # Turn 1 spends $0.105, then turn 2 and the sub-agent's first call spend as much each.
    # Counted from turn 1 that leaves no room under $0.35. Counted from turn 2 it would.
    llm = _SlowModel(_tool_call())
    reply = _turn_that_delegates(
        lambda shared: _delegate(llm, shared, max_cost_per_turn=0.35), tracker=tracker
    )

    assert reply.startswith(REFUSED)
    assert llm.requests == 1


def test_what_another_loop_spends_during_a_turn_counts_toward_its_cap() -> None:
    """A sub-agent left over from the last turn must not spend outside the new turn's cap."""
    session = _Harness(_PaidModel(_tool_call(), _answer()), max_cost_per_turn=0.25)
    session.loop.registry.update_handler(
        "noop", lambda: str(session.tracker.record(PRICED, CALL_USAGE))
    )

    assert _run_turn(session, "turn-2").startswith(REFUSED)
    assert session.llm.requests == 1
