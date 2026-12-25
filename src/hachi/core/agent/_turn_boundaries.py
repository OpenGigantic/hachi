"""Owned per-turn iteration and budget boundary decisions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class _AskBeforeGuardLike(Protocol):
    def confirm_turn_budget(self, turn_budget_reason: str) -> str | None: ...


class IterationAction(StrEnum):
    """Decision taken before entering the next execution-loop iteration."""

    CONTINUE = "continue"
    STOP_ITERATION_LIMIT = "stop_iteration_limit"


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
    """Immutable iteration, budget, and baseline values captured at turn start."""

    max_iterations: int
    max_tokens: int = 0
    max_cost_usd: float = 0.0
    token_safety_ceiling: int = 2_000_000
    max_tokens_per_turn: int = 0
    max_cost_per_turn: float = 0.0
    turn_tokens_start: int = 0
    turn_cost_start: float = 0.0


class TurnBoundaries(Protocol):
    """Owned per-turn state that decides iteration and budget boundaries."""

    @property
    def iterations(self) -> int:
        """Return the current 1-based iteration count (0 before the first iteration)."""
        ...

    def begin_iteration(self) -> IterationAction:
        """Advance into the next iteration if allowed, or report the iteration limit."""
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


class _LoopLimitsLike(Protocol):
    max_tokens: int
    max_cost_usd: float
    _TOKEN_SAFETY_CEILING: int
    max_tokens_per_turn: int
    max_cost_per_turn: float
    _turn_tokens_start: int
    _turn_cost_start: float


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
