"""Production replay harness for deterministic, CI-able eval runs.

Purpose
-------
This module provides the scaffolding that makes ``hachi eval run`` a REAL,
deterministic, CI-able command that needs no live Anthropic API key.

The core mechanism is **record/replay**: every ``ReplayCase`` bundles a
pre-recorded sequence of ``LLMResponse`` objects (the LLM script) together
with an ``EvalCase`` (user input + structural assertions).  At run time,
``make_replay_turn_fn`` builds a real ``ExecutionLoop`` whose LLM transport is
replaced by a ``ScriptedLLMClient`` that replays the recorded responses in
order.  Everything else (the ReAct loop, tool dispatch, memory management)
is real production code.

Anti-fake contract
------------------
1. The replay ``turn_fn`` drives the PRODUCTION ``ExecutionLoop`` class, the
   exact same class exercised by ``test_e2e_loop.py``.  It is NOT a stub that
   returns hand-crafted trajectories.  The only thing scripted/stubbed is the
   LLM transport boundary (the non-deterministic external call).
2. Pass/fail logic is NEVER reimplemented here.  ``run_replay_suite`` calls the
   existing ``run_case`` from ``runner.py`` for every case. That function is the
   audited anti-fake core (it sets ``passed = len(failures) == 0``).
3. ``run_replay_suite`` returns real ``EvalCaseResult`` objects.  The CLI layer
   checks ``result.passed`` and calls ``raise typer.Exit(code=1)`` when any case
   fails.

Cost limitation
---------------
``ScriptedLLMClient`` has no real cost meter; it is entirely offline.
``TurnTrajectory.cost_usd`` is therefore always ``0.0`` for replay-based runs.
Do NOT include ``max_cost_usd`` assertions in ``DEFAULT_REPLAY_SUITE``; checking
a real threshold against a synthetic 0.0 cost would be meaningless.  If you
want to exercise the cost-assertion code path, do it in a unit test with an
explicit synthetic ``TurnTrajectory``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry, TurnDecisionRuntime
from hachi.core.eval.runner import EvalCase, EvalCaseResult, TurnTrajectory, run_case
from hachi.core.llm import BaseLLMClient, LLMResponse, Message

# ---------------------------------------------------------------------------
# Scripted LLM client: production copy of the test harness client.
# DO NOT import this from tests/test_eval_runner.py; keeping both copies
# independent ensures each file is independently runnable and readable.
# ---------------------------------------------------------------------------

logger = logging.getLogger(__name__)
_REPLAY_LIMIT = 10
_EMPTY_SCHEMA: dict[str, object] = {"type": "object", "properties": {}}


def _tool_schema(name: str, description: str = "") -> dict[str, object]:
    """Return a minimal valid tool schema for use with ToolRegistry.register()."""
    return {
        "name": name,
        "description": description or name,
        "input_schema": _EMPTY_SCHEMA,
    }


@dataclass(frozen=True, slots=True)
class ReplayModelRequest:
    """Snapshot of the prompt, messages, and tool schemas sent to the model."""

    messages: tuple[str, ...]
    system_prompt: str | None
    dynamic_system: str | None
    tools: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReplayEvent:
    """Name and canonical JSON payload of a loop event."""

    name: str
    payload: str


@dataclass(frozen=True, slots=True)
class ReplayTrace:
    """Ordered model requests and loop events, followed by the turn outcome."""

    steps: tuple[ReplayModelRequest | ReplayEvent, ...]
    output: str
    error: str | None


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class ScriptedLLMClient(BaseLLMClient):
    """Replay model responses in order, repeating the final one if exhausted.

    Attributes:
        model: Fixed name for model selection and tracing.
        calls: Number of requests seen by the client.
    """

    model: str = "scripted-replay-model"

    def __init__(
        self,
        responses: list[LLMResponse],
        *,
        on_request: Callable[[ReplayModelRequest], None] | None = None,
    ) -> None:
        if not responses:
            raise ValueError("ScriptedLLMClient requires at least one LLMResponse.")
        self._responses = responses
        self._on_request = on_request
        self.calls: int = 0

    def generate(
        self,
        messages: list[Message] | None = None,
        system_prompt: str | None = None,
        tools: list[dict[str, object]] | None = None,
        dynamic_system: str | None = None,
        **kwargs: object,
    ) -> LLMResponse:
        """Return the next scripted response and record the request if enabled."""
        if self._on_request is not None:
            self._on_request(
                ReplayModelRequest(
                    messages=tuple(
                        _canonical_json(message.model_dump()) for message in messages or ()
                    ),
                    system_prompt=system_prompt,
                    dynamic_system=dynamic_system,
                    tools=tuple(_canonical_json(tool) for tool in tools or ()),
                )
            )
        idx = min(self.calls, len(self._responses) - 1)
        resp = self._responses[idx]
        self.calls += 1
        return resp

    def generate_stream(
        self,
        messages: list[Message] | None = None,
        system_prompt: str | None = None,
        tools: list[dict[str, object]] | None = None,
        dynamic_system: str | None = None,
        **kwargs: object,
    ) -> Generator[str, None, LLMResponse]:
        """Yield the response content, then return the full scripted response."""
        response = self.generate(messages, system_prompt, tools, dynamic_system, **kwargs)

        def _gen() -> Generator[str, None, LLMResponse]:
            if response.content:
                yield response.content
            return response

        return _gen()


# ---------------------------------------------------------------------------
# ToolSpec: describes a tool to register in the replay ToolRegistry
# ---------------------------------------------------------------------------


@dataclass
class ToolSpec:
    """A tool definition for use in a ``ReplayCase``.

    Attributes:
        name: Key the model uses to request the tool.
        callable: Deterministic, side-effect-free handler the loop invokes.
        description: Description included in the model request.
    """

    name: str
    callable: Callable[..., object]
    description: str = ""


# ---------------------------------------------------------------------------
# ReplayCase: the unit of record/replay
# ---------------------------------------------------------------------------


@dataclass
class ReplayCase:
    """A self-contained, deterministic eval case bundling the EvalCase + LLM script.

    A ``ReplayCase`` is the record/replay unit:
    - ``case`` carries the user input and structural assertions.
    - ``llm_script`` is the sequence of ``LLMResponse`` objects the scripted LLM
      will return, in order.
    - ``tools`` lists any tools the script will call (must be registered so the
      ``ToolRegistry.execute()`` path doesn't hit "tool not registered" errors).

    Attributes:
        case: User input and assertions to run.
        llm_script: Ordered model responses, with at least one entry.
        tools: Deterministic handlers to register for calls in the script.
    """

    case: EvalCase
    llm_script: list[LLMResponse]
    tools: list[ToolSpec] = field(default_factory=list)


# ---------------------------------------------------------------------------
# make_replay_turn_fn: wires a ReplayCase into a real ExecutionLoop turn_fn
# ---------------------------------------------------------------------------


def make_replay_turn_fn(
    rc: ReplayCase,
    *,
    decision_runtime: TurnDecisionRuntime | None = None,
) -> Callable[[str], TurnTrajectory]:
    """Build a turn_fn that drives a REAL ``ExecutionLoop`` with a scripted LLM.

    This is the anti-fake proof: ``ExecutionLoop`` is the production class.
    ``ScriptedLLMClient`` is deterministic but the ReAct loop, tool dispatch,
    and memory management are all real.  The returned ``TurnTrajectory`` has
    output, tool_calls, and error populated from real execution, not fabricated.

    ``cost_usd`` is always ``0.0`` because the scripted client has no cost meter
    (see the cost limitation in the module docstring).

    Args:
        rc: The :class:`ReplayCase` to build a turn_fn for.
        decision_runtime: Optional turn decision runtime to configure on the loop.

    Returns:
        A callable ``(user_input: str) -> TurnTrajectory`` suitable for passing
        to :func:`~hachi.core.eval.runner.run_case`.
    """
    loop = _build_replay_loop(
        rc, ScriptedLLMClient(rc.llm_script), decision_runtime=decision_runtime
    )

    def turn_fn(user_input: str) -> TurnTrajectory:
        return _run_replay_turn(loop, user_input)

    return turn_fn


def _build_replay_loop(
    replay: ReplayCase,
    client: ScriptedLLMClient,
    on_event: Callable[[str, Mapping[str, object]], None] | None = None,
    *,
    decision_runtime: TurnDecisionRuntime | None = None,
) -> ExecutionLoop:
    registry = ToolRegistry()
    for tool in replay.tools:
        registry.register(_tool_schema(tool.name, tool.description), tool.callable)
    loop = ExecutionLoop(
        llm_client=client,
        registry=registry,
        memory=SubAgentMemory(),
        base_system_prompt="eval-replay",
        on_event=on_event,
    )
    if decision_runtime is not None:
        loop.configure_turn_decision(decision_runtime)
    return loop


def _run_replay_turn(loop: ExecutionLoop, user_input: str) -> TurnTrajectory:
    loop.add_user_message(user_input)
    try:
        output = loop.run(max_iterations=_REPLAY_LIMIT)
        return TurnTrajectory(output=output, tool_calls=loop.last_tool_calls)
    except Exception as exc:  # noqa: BLE001 - A failed eval turn becomes a failed trajectory.
        logger.exception("Replay turn failed")
        return TurnTrajectory(error=str(exc))


def capture_replay_trace(
    replay: ReplayCase,
    *,
    decision_runtime: TurnDecisionRuntime | None = None,
) -> ReplayTrace:
    """Run a fresh scripted turn and capture its observed behavior.

    Args:
        replay: Synthetic input, responses, and deterministic local tools.
            Use fixed tool call IDs and keep secrets and live data out of fixtures.
        decision_runtime: Optional turn decision runtime to configure on the loop.

    Returns:
        The ordered model requests and loop events, with the returned output or error.
    """
    steps: list[ReplayModelRequest | ReplayEvent] = []

    def record_event(name: str, payload: Mapping[str, object]) -> None:
        steps.append(ReplayEvent(name, _canonical_json(dict(payload))))

    client = ScriptedLLMClient(replay.llm_script, on_request=steps.append)
    loop = _build_replay_loop(replay, client, record_event, decision_runtime=decision_runtime)
    try:
        trajectory = _run_replay_turn(loop, replay.case.user_input)
    finally:
        loop.shutdown()
    return ReplayTrace(tuple(steps), trajectory.output, trajectory.error)


def compare_replay_traces(reference: ReplayTrace, candidate: ReplayTrace) -> tuple[str, ...]:
    """Return the first divergent step and any outcome fields that differ.

    Args:
        reference: Expected trace captured from the reference backend.
        candidate: Observed trace from the backend under test.

    Returns:
        Field paths for differences, or an empty tuple if the traces match.
    """
    differences: list[str] = []
    for index, (expected, actual) in enumerate(zip(reference.steps, candidate.steps, strict=False)):
        if expected != actual:
            differences.append(f"steps[{index}]")
            break
    else:
        if len(reference.steps) != len(candidate.steps):
            differences.append(f"steps[{min(len(reference.steps), len(candidate.steps))}]")
    if reference.output != candidate.output:
        differences.append("output")
    if reference.error != candidate.error:
        differences.append("error")
    return tuple(differences)


# ---------------------------------------------------------------------------
# run_replay_suite: run a list of ReplayCases and return EvalCaseResults
# ---------------------------------------------------------------------------


def run_replay_suite(
    suite: list[ReplayCase],
    *,
    decision_runtime: TurnDecisionRuntime | None = None,
) -> list[EvalCaseResult]:
    """Execute every :class:`ReplayCase` in the suite and return results.

    This function NEVER reimplements pass/fail logic.  It delegates each case
    to :func:`~hachi.core.eval.runner.run_case`, which is the audited anti-fake
    core.  Pass/fail is set exactly once: in ``run_case``, as
    ``passed = len(failures) == 0``.

    Args:
        suite: Ordered list of :class:`ReplayCase` objects to run.
        decision_runtime: Optional turn decision runtime to configure on each loop.

    Returns:
        A list of :class:`~hachi.core.eval.runner.EvalCaseResult` objects in the
        same order as ``suite``.
    """
    results: list[EvalCaseResult] = []
    for rc in suite:
        turn_fn = make_replay_turn_fn(rc, decision_runtime=decision_runtime)
        result = run_case(rc.case, turn_fn=turn_fn)
        results.append(result)
    return results
