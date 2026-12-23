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
from typing import TYPE_CHECKING

from hachi.core.agent import (
    TOOL_RESULT_CHARS,
    DelegationTerms,
    delegate_on,
    fit_in_json,
    reports_failure,
    take_time,
)
from hachi.core.llm import record_late_spend, stop_requested

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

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


class _Assignment:
    """One task, the sub-agent that works on it, and whether anyone still waits for it."""

    def __init__(self, index: int, spec: dict[str, str]) -> None:
        self._index = index
        self._role = str(spec.get("role", "researcher"))
        self._task = str(spec.get("task", ""))
        self._context = str(spec.get("context", ""))
        self._given_up = threading.Event()
        self._started_at: float | None = None
        self._given_up_after = 0.0
        self.future: Future[str] = Future()

    def start(
        self, pool: ThreadPoolExecutor, delegate: Callable[[str, str, str], str], limit: float
    ) -> None:
        """Run the task on *pool*, in the context of the turn, so that a Stop reaches it."""
        terms = DelegationTerms(limit + _LAST_CALL_SECONDS, sys.maxsize, self._given_up)
        self.future = pool.submit(contextvars.copy_context().run, self._work, delegate, terms)

    def _work(self, delegate: Callable[[str, str, str], str], terms: DelegationTerms) -> str:
        self._started_at = time.monotonic()
        with delegate_on(terms):
            return delegate(self._role, self._task, self._context)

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
    delegate: Callable[[str, str, str], str],
    specs: Sequence[dict[str, str]],
    limit: float,
    max_workers: int,
    cost_tracker: CostTracker | None,
) -> list[TaskResult]:
    """Run every task, and return one result for each, in the same order.

    Args:
        delegate: Runs a sub-agent for a role, a task, and a context, and returns its report.
        specs: The ``role``, ``task``, and ``context`` of each task.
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
