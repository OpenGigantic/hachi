"""Owned per-turn iteration and budget boundary decisions."""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable


class _AskBeforeGuardLike(Protocol):
    def confirm_turn_budget(self, turn_budget_reason: str) -> str | None: ...


class IterationAction(StrEnum):
    """Decision taken before entering the next execution-loop iteration."""

    CONTINUE = "continue"
    STOP_ITERATION_LIMIT = "stop_iteration_limit"


class InterruptAction(StrEnum):
    """Cooperative cancellation and wall-clock deadline decision."""

    CONTINUE = "continue"
    STOP_CANCELLED = "stop_cancelled"
    STOP_TIME_LIMIT = "stop_time_limit"


class PreModelBudgetAction(StrEnum):
    """Pre-model budget decision taken before generating the next model response."""

    CONTINUE = "continue"
    STOP_SESSION_TOKENS = "stop_session_tokens"
    STOP_SESSION_COST = "stop_session_cost"
    STOP_SAFETY_CEILING = "stop_safety_ceiling"


class PostModelBudgetAction(StrEnum):
    """Post-model per-turn budget decision taken after recording model usage."""

    CONTINUE = "continue"
    STOP_TURN_TOKENS = "stop_turn_tokens"
    CONFIRM_TURN_COST = "confirm_turn_cost"


@dataclass(frozen=True, slots=True)
class TurnBoundaryLimits:
    """Immutable iteration, budget, deadline, and baseline values captured at turn start."""

    max_iterations: int
    max_tokens: int = 0
    max_cost_usd: float = 0.0
    token_safety_ceiling: int = 2_000_000
    max_tokens_per_turn: int = 0
    max_cost_per_turn: float = 0.0
    turn_tokens_start: int = 0
    turn_cost_start: float = 0.0
    wall_deadline: float | None = None


class TurnBoundaries(Protocol):
    """Owned per-turn state that decides iteration and budget boundaries."""

    @property
    def iterations(self) -> int:
        """Return the current 1-based iteration count (0 before the first iteration)."""
        ...

    def begin_iteration(self) -> IterationAction:
        """Advance into the next iteration if allowed, or report the iteration limit."""
        ...

    def check_interrupt(self, *, cancelled: bool, now_monotonic: float) -> InterruptAction:
        """Evaluate cooperative cancellation and the turn's wall-clock deadline."""
        ...

    def check_pre_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        cache_read_tokens: int,
        estimated_cost_usd: float,
        next_call_max_tokens: int,
    ) -> PreModelBudgetAction:
        """Evaluate session token/cost caps and the pre-flight safety ceiling."""
        ...

    def check_post_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        estimated_cost_usd: float,
    ) -> PostModelBudgetAction:
        """Evaluate per-turn token and cost deltas against the turn-start baseline."""
        ...


class TurnBoundariesFactory(Protocol):
    """Factory creating one owned :class:`TurnBoundaries` instance per turn."""

    def __call__(self, limits: TurnBoundaryLimits) -> TurnBoundaries:
        """Create a fresh per-turn boundary state for *limits*."""
        ...


class PythonTurnBoundaries:
    """Pure-Python reference implementation of per-turn iteration and budget boundaries."""

    def __init__(self, limits: TurnBoundaryLimits) -> None:
        self._limits = limits
        self._iterations = 0

    @property
    def iterations(self) -> int:
        """Return the current 1-based iteration count (0 before the first iteration)."""
        return self._iterations

    def begin_iteration(self) -> IterationAction:
        """Advance into the next iteration if below ``max_iterations``."""
        if self._iterations < self._limits.max_iterations:
            self._iterations += 1
            return IterationAction.CONTINUE
        return IterationAction.STOP_ITERATION_LIMIT

    def check_interrupt(self, *, cancelled: bool, now_monotonic: float) -> InterruptAction:
        """Evaluate cancellation before the wall-clock deadline."""
        if cancelled:
            return InterruptAction.STOP_CANCELLED
        deadline = self._limits.wall_deadline
        if deadline is not None and now_monotonic >= deadline:
            return InterruptAction.STOP_TIME_LIMIT
        return InterruptAction.CONTINUE

    def check_pre_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        cache_read_tokens: int,
        estimated_cost_usd: float,
        next_call_max_tokens: int,
    ) -> PreModelBudgetAction:
        """Check session budgets and the pre-flight safety ceiling (BB-116)."""
        if not has_cost_tracker:
            return PreModelBudgetAction.CONTINUE
        if self._limits.max_tokens > 0 and total_tokens >= self._limits.max_tokens:
            return PreModelBudgetAction.STOP_SESSION_TOKENS
        if self._limits.max_cost_usd > 0 and estimated_cost_usd >= self._limits.max_cost_usd:
            return PreModelBudgetAction.STOP_SESSION_COST
        consumed = total_tokens - cache_read_tokens
        projected = consumed + next_call_max_tokens
        if projected >= self._limits.token_safety_ceiling:
            return PreModelBudgetAction.STOP_SAFETY_CEILING
        return PreModelBudgetAction.CONTINUE

    def check_post_model_budget(
        self,
        *,
        has_cost_tracker: bool,
        total_tokens: int,
        estimated_cost_usd: float,
    ) -> PostModelBudgetAction:
        """Check per-turn token and cost deltas against the turn baseline."""
        if not has_cost_tracker or (
            self._limits.max_cost_per_turn <= 0 and self._limits.max_tokens_per_turn <= 0
        ):
            return PostModelBudgetAction.CONTINUE
        turn_tokens = total_tokens - self._limits.turn_tokens_start
        turn_cost = estimated_cost_usd - self._limits.turn_cost_start
        if self._limits.max_tokens_per_turn > 0 and turn_tokens >= self._limits.max_tokens_per_turn:
            return PostModelBudgetAction.STOP_TURN_TOKENS
        if self._limits.max_cost_per_turn > 0 and turn_cost >= self._limits.max_cost_per_turn:
            return PostModelBudgetAction.CONFIRM_TURN_COST
        return PostModelBudgetAction.CONTINUE


def create_python_turn_boundaries(limits: TurnBoundaryLimits) -> TurnBoundaries:
    """Create a pure-Python :class:`TurnBoundaries` instance for one turn."""
    return PythonTurnBoundaries(limits)


class _CostSnapshotLike(Protocol):
    total_tokens: int
    cache_read_tokens: int
    estimated_cost_usd: float


class _CostTrackerLike(Protocol):
    def snapshot(self) -> _CostSnapshotLike: ...


class _CancelEventLike(Protocol):
    def is_set(self) -> bool: ...


class _LoopInterruptLike(Protocol):
    _cancel_event: _CancelEventLike
    _wall_deadline: float | None


class _LoopLimitsLike(Protocol):
    max_tokens: int
    max_cost_usd: float
    _TOKEN_SAFETY_CEILING: int
    max_tokens_per_turn: int
    max_cost_per_turn: float
    _turn_tokens_start: int
    _turn_cost_start: float
    _wall_deadline: float | None


def limits_for_loop(loop: _LoopLimitsLike, max_iterations: int) -> TurnBoundaryLimits:
    """Snapshot immutable turn-boundary limits from an ``ExecutionLoop`` at turn start."""
    return TurnBoundaryLimits(
        max_iterations=max_iterations,
        max_tokens=loop.max_tokens,
        max_cost_usd=loop.max_cost_usd,
        token_safety_ceiling=loop._TOKEN_SAFETY_CEILING,
        max_tokens_per_turn=loop.max_tokens_per_turn,
        max_cost_per_turn=loop.max_cost_per_turn,
        turn_tokens_start=loop._turn_tokens_start,
        turn_cost_start=loop._turn_cost_start,
        wall_deadline=loop._wall_deadline,
    )


def resolve_stream_boundaries(
    boundaries: TurnBoundaries | None,
    wall_deadline: float | None,
) -> TurnBoundaries:
    """Return *boundaries* when supplied, or a fallback Python instance for direct calls."""
    if boundaries is not None:
        return boundaries
    return PythonTurnBoundaries(TurnBoundaryLimits(max_iterations=1, wall_deadline=wall_deadline))


def evaluate_interrupt(
    boundaries: TurnBoundaries,
    *,
    cancelled: bool,
    has_wall_deadline: bool,
    clock: Callable[[], float] | None = None,
) -> InterruptAction:
    """Evaluate cooperative cancellation and the wall-clock deadline.

    Reads the monotonic clock only when the turn is not already cancelled and a
    deadline is configured, avoiding extra clock calls when deadlines are off.
    """
    if cancelled or not has_wall_deadline:
        now = 0.0
    else:
        now = time.monotonic() if clock is None else clock()
    return boundaries.check_interrupt(cancelled=cancelled, now_monotonic=now)


def evaluate_loop_interrupt(
    boundaries: TurnBoundaries,
    loop: _LoopInterruptLike,
    *,
    clock: Callable[[], float] | None = None,
) -> InterruptAction:
    """Evaluate cancellation and wall-clock deadline for an ``ExecutionLoop``."""
    return evaluate_interrupt(
        boundaries,
        cancelled=loop._cancel_event.is_set(),
        has_wall_deadline=loop._wall_deadline is not None,
        clock=clock,
    )


@dataclass(frozen=True, slots=True)
class InterruptOutcome:
    """Formatted host event, task summary, and response text for a turn interrupt."""

    event_name: str
    event_payload: dict[str, object]
    task_summary: str
    response_text: str


def format_interrupt_outcome(
    action: InterruptAction,
    *,
    partial_text: str,
    max_wall_seconds: float,
    mid_stream: bool,
    time_limit_event: str,
) -> InterruptOutcome:
    """Format the event payload, memory summary, and user text for a stop interrupt."""
    if action is InterruptAction.STOP_CANCELLED:
        summary = (
            f"Cancelled (mid-stream): {partial_text[:80]}"
            if mid_stream
            else f"Cancelled: {partial_text[:80]}"
        )
        return InterruptOutcome(
            event_name="session_cancelled",
            event_payload={"partial_text": partial_text, "status": "user_cancel"},
            task_summary=summary,
            response_text=f"[CANCELLED] {partial_text}" if partial_text else "[CANCELLED]",
        )
    summary = (
        f"Partial (time limit, mid-stream): {partial_text[:80]}"
        if mid_stream
        else f"Partial (time limit): {partial_text[:80]}"
    )
    partial_suffix = f" Partial: {partial_text}" if partial_text else ""
    return InterruptOutcome(
        event_name=time_limit_event,
        event_payload={
            "elapsed_s": max_wall_seconds,
            "partial_text": partial_text,
            "status": "time_limit",
        },
        task_summary=summary,
        response_text=(
            f"[TIME LIMIT REACHED] Turn exceeded {max_wall_seconds:.0f}s "
            f"wall-clock limit.{partial_suffix}"
        ),
    )


def evaluate_pre_model_budget(
    boundaries: TurnBoundaries,
    *,
    limits: TurnBoundaryLimits,
    cost_tracker: _CostTrackerLike | None,
    turn_client: object,
) -> tuple[str, bool] | None:
    """Evaluate pre-model budgets and format the stop reason for ``ExecutionLoop``.

    Returns:
        ``(reason, is_safety_ceiling)`` when the turn must stop, or ``None`` to continue.
    """
    if cost_tracker is None:
        action = boundaries.check_pre_model_budget(
            has_cost_tracker=False,
            total_tokens=0,
            cache_read_tokens=0,
            estimated_cost_usd=0.0,
            next_call_max_tokens=0,
        )
        total_tokens = 0
        cache_read_tokens = 0
        estimated_cost_usd = 0.0
        next_call_max_tokens = 0
    else:
        snap = cost_tracker.snapshot()
        raw_max_tokens = getattr(turn_client, "max_tokens", 0) or 0
        next_call_max_tokens = int(raw_max_tokens)
        total_tokens = int(snap.total_tokens)
        cache_read_tokens = int(snap.cache_read_tokens)
        estimated_cost_usd = float(snap.estimated_cost_usd)
        action = boundaries.check_pre_model_budget(
            has_cost_tracker=True,
            total_tokens=total_tokens,
            cache_read_tokens=cache_read_tokens,
            estimated_cost_usd=estimated_cost_usd,
            next_call_max_tokens=next_call_max_tokens,
        )

    if action is PreModelBudgetAction.CONTINUE:
        return None
    if action is PreModelBudgetAction.STOP_SESSION_TOKENS:
        return (
            f"token budget reached ({total_tokens:,} >= {limits.max_tokens:,})",
            False,
        )
    if action is PreModelBudgetAction.STOP_SESSION_COST:
        return (
            f"cost budget reached (~${estimated_cost_usd:.4f} >= ${limits.max_cost_usd:.2f})",
            False,
        )
    consumed = total_tokens - cache_read_tokens
    return (
        f"token safety ceiling reached ({consumed:,} "
        f"+ up to {next_call_max_tokens:,} for the next call "
        f">= {limits.token_safety_ceiling:,})",
        True,
    )


def evaluate_post_model_budget(
    boundaries: TurnBoundaries,
    *,
    limits: TurnBoundaryLimits,
    cost_tracker: _CostTrackerLike | None,
    ask_before_guard: _AskBeforeGuardLike,
) -> str | None:
    """Evaluate per-turn budgets and run host spend confirmation when required.

    Returns:
        A stop reason string if the turn must stop, or ``None`` to continue.
    """
    if cost_tracker is None:
        action = boundaries.check_post_model_budget(
            has_cost_tracker=False,
            total_tokens=0,
            estimated_cost_usd=0.0,
        )
        turn_tokens = 0
        turn_cost = 0.0
    else:
        snap = cost_tracker.snapshot()
        total_tokens = int(snap.total_tokens)
        estimated_cost_usd = float(snap.estimated_cost_usd)
        turn_tokens = total_tokens - limits.turn_tokens_start
        turn_cost = estimated_cost_usd - limits.turn_cost_start
        action = boundaries.check_post_model_budget(
            has_cost_tracker=True,
            total_tokens=total_tokens,
            estimated_cost_usd=estimated_cost_usd,
        )

    if action is PostModelBudgetAction.CONTINUE:
        return None
    if action is PostModelBudgetAction.STOP_TURN_TOKENS:
        return f"per-turn token limit reached ({turn_tokens:,} >= {limits.max_tokens_per_turn:,})"
    reason = f"per-turn cost limit reached (~${turn_cost:.4f} >= ${limits.max_cost_per_turn:.2f})"
    return ask_before_guard.confirm_turn_budget(reason)
