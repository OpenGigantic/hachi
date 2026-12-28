"""Per-turn tool execution safety guards: doom-loop, call cap, and bounded wait."""

from __future__ import annotations

import concurrent.futures
import functools
import json
import time
from typing import TYPE_CHECKING, Any

from hachi.core.agent._tool_time import ToolTime, tool_time
from hachi.core.llm import current_stops, record_late_spend, stop_requested, stoppable_by
from hachi.core.security import (
    AskBeforePolicy,
    check_tool_ask_before,
    commands_end_when,
    confirm_spend_over_threshold,
    tool_approvals,
)

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Sequence
    from typing import Protocol

    from hachi.core.agent._turn_context import TurnContext
    from hachi.core.llm import CostTracker, ToolCall
    from hachi.core.memory import MemoryChanges
    from hachi.core.security import ActionApprover, TurnApprovals

    class _LoopGuardConfig(Protocol):
        max_tool_calls_per_turn: int
        per_tool_timeout_seconds: float
        _cancel_event: threading.Event
        _wall_deadline: float | None
        _current_turn_context: TurnContext | None
        cost_tracker: CostTracker | None


DEFAULT_MAX_TOOL_CALLS_PER_TURN = 100
DEFAULT_MAX_IDENTICAL_TOOL_REPEATS = 3
DEFAULT_PER_TOOL_TIMEOUT_SECONDS = 120.0
_WAIT_SLICE_SECONDS = 0.2
# These use the same files. A model asks for "make a folder" and "copy a file into it" in one
# step, so they run one after another, in the order of the calls (BB-518).
_USE_THE_FILES = frozenset(
    {
        "attach_file",
        "edit_file",
        "find_files",
        "python_sandbox",
        "query_file",
        "read_file",
        "rollback_changes",
        "run_shell_script",
        "run_terminal_command",
        "write_file",
    }
)

ToolOutcome = tuple[Any, bool, Any]


class AskBeforeGuard:
    """Enforce ``[permissions.ask_before]`` confirmations for tools and per-turn spend."""

    def __init__(
        self,
        policy: AskBeforePolicy | None,
        approver: ActionApprover | None,
    ) -> None:
        self._policy = policy
        self._approver = approver
        self._turn_spend_approved: bool = False

    def reset_turn(self) -> None:
        """Reset per-turn confirmation state at the start of each ``run()``."""
        if self._policy is not None:
            self._turn_spend_approved = False

    @property
    def turn_spend_approved(self) -> bool:
        """Whether the person already cleared this turn to go over its cost cap."""
        return self._turn_spend_approved

    def check_tool(self, tool_call: ToolCall) -> str | None:
        """Return a denial message if *tool_call* is blocked by ``ask_before``, else ``None``."""
        return check_tool_ask_before(self._policy, self._approver, tool_call.name, tool_call.input)

    def confirm_turn_budget(self, turn_budget_reason: str) -> str | None:
        """Return a stop reason if the loop must stop, or ``None`` if cleared to continue."""
        is_cost_limit = (
            "per-turn cost limit" in turn_budget_reason or "turn cost cap" in turn_budget_reason
        )
        if is_cost_limit and self._turn_spend_approved:
            return None
        approved, reason = confirm_spend_over_threshold(
            self._policy,
            self._approver,
            turn_budget_reason=turn_budget_reason,
            is_cost_limit=is_cost_limit,
        )
        if approved:
            self._turn_spend_approved = True
            return None
        return reason


def _resolved_error_future(message: str) -> concurrent.futures.Future[ToolOutcome]:
    future: concurrent.futures.Future[ToolOutcome] = concurrent.futures.Future()
    future.set_result((message, True, None))
    return future


def _call_signature(tool_call: ToolCall) -> tuple[str, str]:
    return (tool_call.name, json.dumps(tool_call.input, sort_keys=True, default=str))


def _run_in_turn(
    approvals: TurnApprovals | None,
    changes: MemoryChanges | None,
    stops: Sequence[threading.Event | None],
    limit: ToolTime,
    run: Callable[..., ToolOutcome],
    *args: object,
) -> ToolOutcome:
    """Run a tool on a worker thread, where it can ask for approval if the turn can.

    Once the turn is stopped, or waits no longer for this call, the tool's own model calls,
    such as a sub-agent's, end too, and so do its commands. What the tool changes in the
    memory is noted in *changes*.
    """
    from hachi.core.memory import watch_memory

    with (
        tool_approvals(approvals),
        stoppable_by(*stops, limit.given_up),
        commands_end_when(stop_requested),
        watch_memory(changes),
        tool_time(limit),
    ):
        return run(*args)


class TurnToolGuard:
    """Track per-turn tool-call volume and consecutive identical-call loops."""

    def __init__(
        self,
        *,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS_PER_TURN,
        max_identical_repeats: int = DEFAULT_MAX_IDENTICAL_TOOL_REPEATS,
        cancel_event: threading.Event | None = None,
        wall_deadline: float | None = None,
        per_tool_timeout: float = DEFAULT_PER_TOOL_TIMEOUT_SECONDS,
    ) -> None:
        self._max_tool_calls = max_tool_calls
        self._max_identical_repeats = max_identical_repeats
        self._cancel_event = cancel_event
        self._wall_deadline = wall_deadline
        self._per_tool_timeout = per_tool_timeout
        self._calls_in_turn = 0
        self._last_signature: tuple[str, str] | None = None
        self._repeat_count = 0
        self._approvals: TurnApprovals | None = None
        self._cost_tracker: CostTracker | None = None
        self._limits: dict[concurrent.futures.Future[ToolOutcome], ToolTime] = {}
        self._waiting: dict[
            concurrent.futures.Future[ToolOutcome],
            Callable[[], concurrent.futures.Future[ToolOutcome]],
        ] = {}

    @classmethod
    def for_loop(cls, loop: _LoopGuardConfig) -> TurnToolGuard:
        """Build a turn guard from an ``ExecutionLoop`` instance's current settings."""
        guard = cls(
            max_tool_calls=loop.max_tool_calls_per_turn,
            cancel_event=loop._cancel_event,
            wall_deadline=loop._wall_deadline,
            per_tool_timeout=loop.per_tool_timeout_seconds,
        )
        if loop._current_turn_context is not None:
            guard._approvals = loop._current_turn_context.approvals
        guard._cost_tracker = loop.cost_tracker
        return guard

    def await_result(self, future: concurrent.futures.Future[ToolOutcome]) -> ToolOutcome:
        """Wait for *future* using this turn's cancel event and timeout settings.

        A call that waited for the ones before it starts now, unless the turn is over.
        """
        limit = self._limits.get(future) or self._new_limit()
        start = self._waiting.pop(future, None)
        is_over = _is_stopped(self._cancel_event) or (
            self._wall_deadline is not None and time.monotonic() >= self._wall_deadline
        )
        if start is not None and not is_over:
            future = start()
        outcome = await_tool_future(
            future, cancel_event=self._cancel_event, limit=limit, approvals=self._approvals
        )
        if not future.done():
            future.add_done_callback(lambda _: self._record_late_spend())
        return outcome

    def _record_late_spend(self) -> None:
        """Save what a tool spent after its turn stopped waiting for it (BB-586).

        A sub-agent notes what a stopped call cost a moment later than the turn ends.
        """
        tracker = self._cost_tracker
        if tracker is not None and tracker.spend_scope.has_new_spend(
            tracker.snapshot().estimated_cost_usd
        ):
            record_late_spend(tracker)

    def _new_limit(self) -> ToolTime:
        return ToolTime(self._per_tool_timeout, self._wall_deadline)

    def _rejection_reason(self, tool_call: ToolCall) -> str | None:
        if self._max_tool_calls > 0 and self._calls_in_turn >= self._max_tool_calls:
            return (
                f"Error: Per-turn tool-call limit ({self._max_tool_calls}) exceeded. "
                "Summarize your progress and stop calling tools."
            )
        signature = _call_signature(tool_call)
        if signature == self._last_signature:
            self._repeat_count += 1
        else:
            self._last_signature = signature
            self._repeat_count = 1
        if self._max_identical_repeats > 0 and self._repeat_count >= self._max_identical_repeats:
            return (
                f"Error: Repeated identical call to '{tool_call.name}' detected "
                f"({self._repeat_count} times in a row). Change your approach or answer the user."
            )
        self._calls_in_turn += 1
        return None

    def submit_batch(
        self,
        pool: concurrent.futures.ThreadPoolExecutor,
        executor: Callable[[ToolCall, object, object], ToolOutcome],
        tool_calls: Sequence[ToolCall],
        otel_ctx: object,
        trace_ctx: object,
    ) -> dict[str, concurrent.futures.Future[ToolOutcome]]:
        """Submit allowed tool calls to *pool* and short-circuit guarded ones.

        The calls run at the same time, except those that use the files. Of these, only the
        first starts now. Each other one starts in :meth:`await_result`, so collect the
        results in the order of the calls.
        """
        from hachi.core.memory import current_changes

        stops = (*current_stops(), self._cancel_event)
        in_turn = functools.partial(_run_in_turn, self._approvals, current_changes(), stops)
        futures: dict[str, concurrent.futures.Future[ToolOutcome]] = {}
        uses_the_files = False
        for tool_call in tool_calls:
            reason = self._rejection_reason(tool_call)
            if reason is not None:
                futures[tool_call.id] = _resolved_error_future(reason)
            else:
                limit = self._new_limit()
                run = functools.partial(in_turn, limit, executor)
                start = functools.partial(pool.submit, run, tool_call, otel_ctx, trace_ctx)
                if uses_the_files and tool_call.name in _USE_THE_FILES:
                    futures[tool_call.id] = concurrent.futures.Future()
                    self._waiting[futures[tool_call.id]] = start
                else:
                    futures[tool_call.id] = start()
                uses_the_files = uses_the_files or tool_call.name in _USE_THE_FILES
                self._limits[futures[tool_call.id]] = limit
        return futures


def _compute_deadline(
    wall_deadline: float | None, per_tool_timeout: float
) -> tuple[float | None, float]:
    now = time.monotonic()
    deadlines: list[float] = []
    if per_tool_timeout > 0:
        deadlines.append(now + per_tool_timeout)
    if wall_deadline is not None:
        deadlines.append(wall_deadline)
    if not deadlines:
        return None, 0.0
    effective = min(deadlines)
    return effective, max(0.0, effective - now)


def _is_stopped(cancel_event: threading.Event | None) -> bool:
    return stop_requested() or (cancel_event is not None and cancel_event.is_set())


def await_tool_future(
    future: concurrent.futures.Future[ToolOutcome],
    *,
    cancel_event: threading.Event | None,
    limit: ToolTime,
    approvals: TurnApprovals | None = None,
) -> ToolOutcome:
    """Wait for a submitted tool future with cancellation and timeout enforcement.

    The time a person takes to answer an approval request doesn't count against the usual
    limit, only against the end of the turn.
    """
    wall_deadline = limit.turn_ends_at
    deadline, budget = _compute_deadline(wall_deadline, limit.limit)
    waited_before = approvals.waited_seconds() if approvals is not None else 0.0
    while True:
        if _is_stopped(cancel_event):
            limit.given_up.set()
            future.cancel()
            return ("Error: Tool call cancelled.", True, None)
        slice_timeout = _WAIT_SLICE_SECONDS
        if deadline is not None:
            extended = max(deadline, limit.needed_until)
            if approvals is not None:
                extended += approvals.waited_seconds() - waited_before
            if wall_deadline is not None:
                extended = min(extended, wall_deadline)
            remaining = extended - time.monotonic()
            if remaining <= 0:
                limit.given_up.set()
                future.cancel()
                return (
                    f"Error: Tool execution timed out after {budget:.1f}s.",
                    True,
                    None,
                )
            slice_timeout = min(_WAIT_SLICE_SECONDS, remaining)
        try:
            return future.result(timeout=slice_timeout)
        except concurrent.futures.TimeoutError:
            continue
