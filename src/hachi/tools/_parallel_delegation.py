"""Run several delegated tasks side by side, and collect what they return.

A task that takes too long is given up: its sub-agent stops at its next step, and the
results of the others come back.
"""

from __future__ import annotations

import contextvars
import json
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_for_futures
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Protocol

from hachi.core.agent import (
    TOOL_RESULT_CHARS,
    DelegationTerms,
    delegate_on,
    fit_in_json,
    reports_failure,
    take_time,
)
from hachi.core.llm import record_late_spend, stop_requested
from hachi.core.obs.trace import attach_otel_context, copy_otel_context, detach_otel_context

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import Any

    from hachi.core.llm import CostTracker

_WAIT_SECONDS = 0.2
# A sub-agent that is given up finishes its last model call, so that its cost is counted.
_LAST_CALL_SECONDS = 120.0


@dataclass(frozen=True, slots=True)
class TaskResult:
    """What became of one task, as the main agent reads it.

    Attributes:
        index: The task's place in the call.
        role: The sub-agent's role.
        task: The start of the task's text.
        status: ``ok``, ``error``, or ``timeout``.
        output: The sub-agent's report, or why there is none.
    """

    index: int
    role: str
    task: str
    status: str
    output: str


@dataclass(frozen=True, slots=True)
class DelegationCaps:
    """Parent budget caps forwarded to delegated sub-agents."""

    max_cost_usd: float = 0.0
    max_tokens: int = 0
    max_cost_per_turn: float = 0.0
    max_tokens_per_turn: int = 0


class TaskDelegate(Protocol):
    """Runs one delegated task, with optional write targets and a model."""

    def __call__(
        self,
        role: str,
        task: str,
        context: str = "",
        *,
        write_targets: list[str] | None = None,
        model: str | None = None,
    ) -> str: ...


class _Assignment:
    """One task, the sub-agent that works on it, and whether anyone still waits for it."""

    def __init__(self, index: int, spec: Mapping[str, Any]) -> None:
        self._index = index
        self._role = str(spec.get("role", "researcher"))
        self._task = str(spec.get("task", ""))
        self._context = str(spec.get("context", ""))
        raw_targets = spec.get("write_targets")
        self._write_targets = (
            [str(target) for target in raw_targets] if isinstance(raw_targets, list) else None
        )
        raw_model = spec.get("model")
        self._model = raw_model if isinstance(raw_model, str) and raw_model else None
        self._given_up = threading.Event()
        self._started_at: float | None = None
        self._given_up_after = 0.0
        self._otel_ctx: object = None
        self.future: Future[str] = Future()

    def start(self, pool: ThreadPoolExecutor, delegate: TaskDelegate, limit: float) -> None:
        """Run the task on *pool*, in the context of the turn, so that a Stop reaches it."""
        terms = DelegationTerms(limit + _LAST_CALL_SECONDS, sys.maxsize, self._given_up)
        self._otel_ctx = copy_otel_context()
        self.future = pool.submit(contextvars.copy_context().run, self._work, delegate, terms)

    def _work(self, delegate: TaskDelegate, terms: DelegationTerms) -> str:
        self._started_at = time.monotonic()
        otel_token = attach_otel_context(self._otel_ctx)
        try:
            with delegate_on(terms):
                if self._write_targets is None and self._model is None:
                    return delegate(self._role, self._task, self._context)
                return delegate(
                    self._role,
                    self._task,
                    self._context,
                    write_targets=self._write_targets,
                    model=self._model,
                )
        finally:
            detach_otel_context(otel_token)

    def seconds(self) -> float:
        """Return how long the sub-agent has worked."""
        return 0.0 if self._started_at is None else time.monotonic() - self._started_at

    def give_up(self, limit: float, cost_tracker: CostTracker | None) -> None:
        """Stop the sub-agent at its next step, and count what it still spends.

        A task that is done keeps its result.
        """
        if self.future.done():
            return
        self._given_up_after = min(self.seconds(), limit)
        self._given_up.set()
        if not self.future.cancel() and cost_tracker is not None:
            self.future.add_done_callback(lambda _: record_late_spend(cost_tracker))

    def result(self) -> TaskResult:
        """Return what became of the task, once it is done or given up."""
        status, output = self._outcome()
        return TaskResult(self._index, self._role, self._task[:100], status, output)

    def _outcome(self) -> tuple[str, str]:
        if self._started_at is None:
            return "timeout", (
                "This task was not started, because the others took all the time there was. "
                "Delegate it again if you still need it."
            )
        if self._given_up.is_set():
            return "timeout", (
                f"The sub-agent didn't finish within {_in_seconds(self._given_up_after)}, so it "
                "was told to stop. What it did until then stays, such as the files it wrote. "
                "Consider breaking the task into smaller steps."
            )
        if (error := self.future.exception()) is not None:
            return "error", f"Sub-agent error: {error}"
        report = self.future.result()
        return "error" if reports_failure(report) else "ok", report


def run_tasks(
    delegate: TaskDelegate,
    specs: Sequence[Mapping[str, Any]],
    limit: float,
    max_workers: int,
    cost_tracker: CostTracker | None,
) -> list[TaskResult]:
    """Run every task, and return one result for each, in the same order.

    Args:
        delegate: Runs a sub-agent for a role, a task, and a context, and returns its report.
        specs: The ``role``, ``task``, optional ``context``, ``write_targets``, and ``model``
            of each task.
        limit: How many seconds each task gets, counted from its own start.
        max_workers: How many run at the same time.
        cost_tracker: Counts what a sub-agent spends after it is given up.
    """
    assignments = [_Assignment(index, spec) for index, spec in enumerate(specs)]
    rounds = -(-len(assignments) // max_workers)
    ends_at = time.monotonic() + take_time(rounds * limit)
    pool = ThreadPoolExecutor(min(max_workers, len(specs)), thread_name_prefix="hachi-subagent")
    waiting = assignments
    try:
        for assignment in assignments:
            assignment.start(pool, delegate, limit)
        while waiting and time.monotonic() < ends_at and not stop_requested():
            futures = [assignment.future for assignment in waiting]
            wait_for_futures(futures, timeout=_WAIT_SECONDS, return_when=FIRST_COMPLETED)
            waiting = [assignment for assignment in waiting if not assignment.future.done()]
            for late in [assignment for assignment in waiting if assignment.seconds() >= limit]:
                late.give_up(limit, cost_tracker)
                waiting.remove(late)
    finally:
        for assignment in waiting:
            assignment.give_up(limit, cost_tracker)
        # Waiting for the sub-agents that were given up would defeat the limit.
        pool.shutdown(wait=False, cancel_futures=True)
    return [assignment.result() for assignment in assignments]


def render_results(results: Sequence[TaskResult], left_out: int) -> str:
    """Return the JSON that the main agent reads, short enough to reach it uncut.

    Args:
        results: What became of each task.
        left_out: How many tasks of the call were beyond the limit.
    """
    done = sum(result.status == "ok" for result in results)
    summary = f"{done}/{len(results)} tasks completed successfully."
    if left_out:
        summary += (
            f" Not started: the last {left_out}, because one call takes at most "
            f"{len(results)} tasks."
        )
    room = TOOL_RESULT_CHARS - len(_as_json([replace(r, output="") for r in results], summary))
    outputs = fit_in_json([result.output for result in results], room)
    fitted = [replace(r, output=text) for r, text in zip(results, outputs, strict=True)]
    return _as_json(fitted, summary)


def _as_json(results: Sequence[TaskResult], summary: str) -> str:
    document = {"results": [asdict(result) for result in results], "summary": summary}
    return json.dumps(document, indent=2, ensure_ascii=False)


def _in_seconds(seconds: float) -> str:
    number = f"{round(seconds, 1):g}"
    return f"{number} second" if number == "1" else f"{number} seconds"
