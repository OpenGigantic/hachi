"""Shared cancellation, budget-anchoring, and parallel batch controls for delegation."""

from __future__ import annotations

import contextlib
import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as futures_wait
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from hachi.core.agent import SubAgentRuntime, ToolRegistry

_PARALLEL_MAX_WORKERS = 3
_PARALLEL_DEFAULT_TIMEOUT = 300
_CANCEL_POLL_SLICE = 0.1


class _CancelLike(Protocol):
    """Minimal read-only cancel signal."""

    def is_set(self) -> bool:
        """Return True when cancellation has been requested."""


class _CostSnapshotLike(Protocol):
    """Minimal CostTracker snapshot attributes needed for budget anchoring."""

    estimated_cost_usd: float
    total_tokens: int


class _CostTrackerLike(Protocol):
    """Minimal CostTracker interface needed for budget anchoring."""

    def snapshot(self) -> _CostSnapshotLike:
        """Return the current cumulative spend snapshot."""


@dataclass(frozen=True, slots=True)
class DelegationBudgetCaps:
    """Parent session and per-turn budget caps forwarded to delegated sub-agents."""

    max_cost_usd: float = 0.0
    max_tokens: int = 0
    max_cost_per_turn: float = 0.0
    max_tokens_per_turn: int = 0


@dataclass(frozen=True, slots=True)
class _BatchOverride:
    """Thread-local per-batch override for shared budget ceilings and cancellation."""

    cancel_event: _CancelLike | None = None
    max_cost_usd: float = 0.0
    max_tokens: int = 0


class _CompositeCancelToken:
    """Read-only cancel token that reports set when either local or parent is set."""

    def __init__(self, local: threading.Event, parent: _CancelLike | None = None) -> None:
        self._local = local
        self._parent = parent

    def is_set(self) -> bool:
        """Return True when either local cancellation or parent cancellation fired."""
        if self._local.is_set():
            return True
        return self._parent is not None and bool(self._parent.is_set())


_BATCH_LOCAL = threading.local()


@contextlib.contextmanager
def active_batch_override(override: _BatchOverride) -> Iterator[None]:
    """Bind *override* on the current worker thread for one delegated task call."""
    previous = getattr(_BATCH_LOCAL, "override", None)
    _BATCH_LOCAL.override = override
    try:
        yield
    finally:
        _BATCH_LOCAL.override = previous


def current_batch_override() -> _BatchOverride | None:
    """Return the active thread-local batch override, if any."""
    value = getattr(_BATCH_LOCAL, "override", None)
    return value if isinstance(value, _BatchOverride) else None


def anchor_shared_budget_caps(
    cost_tracker: _CostTrackerLike | None,
    caps: DelegationBudgetCaps,
) -> tuple[float, int]:
    """Anchor per-turn caps to the current CostTracker snapshot for a delegation batch.

    Ensures N parallel (or multi-wave) sub-agents share one combined per-turn ceiling
    instead of each sub-agent receiving a fresh full per-turn allowance (BB-371).
    """
    eff_cost = caps.max_cost_usd
    eff_tokens = caps.max_tokens
    if cost_tracker is None:
        return eff_cost, eff_tokens
    snap = cost_tracker.snapshot()
    if caps.max_cost_per_turn > 0:
        anchored_cost = float(snap.estimated_cost_usd) + caps.max_cost_per_turn
        eff_cost = min(eff_cost, anchored_cost) if eff_cost > 0 else anchored_cost
    if caps.max_tokens_per_turn > 0:
        anchored_tokens = int(snap.total_tokens) + caps.max_tokens_per_turn
        eff_tokens = min(eff_tokens, anchored_tokens) if eff_tokens > 0 else anchored_tokens
    return eff_cost, eff_tokens


def resolve_effective_runtime_controls(
    cancel_box: list[_CancelLike | None],
    caps: DelegationBudgetCaps,
) -> tuple[_CancelLike | None, float, int]:
    """Merge shared cancel_box and any thread-local parallel batch override."""
    override = current_batch_override()
    eff_cost = caps.max_cost_usd
    eff_tokens = caps.max_tokens
    cancel_event: _CancelLike | None = cancel_box[0] if cancel_box else None
    if override is not None:
        if override.cancel_event is not None:
            cancel_event = override.cancel_event
        if override.max_cost_usd > 0:
            eff_cost = (
                min(eff_cost, override.max_cost_usd) if eff_cost > 0 else override.max_cost_usd
            )
        if override.max_tokens > 0:
            eff_tokens = (
                min(eff_tokens, override.max_tokens) if eff_tokens > 0 else override.max_tokens
            )
    return cancel_event, eff_cost, eff_tokens


@dataclass(frozen=True, slots=True)
class DelegatedRuntimeSpec:
    """Bundle of arguments needed to instantiate a delegated ``SubAgentRuntime``."""

    role: str
    task: str
    context: str | None
    tool_registry: ToolRegistry
    llm_client: object
    model: str | None
    on_event: Callable[..., None] | None
    cost_tracker: _CostTrackerLike | None


def build_delegated_runtime(
    runtime_cls: Callable[..., SubAgentRuntime],
    spec: DelegatedRuntimeSpec,
    cancel_box: list[_CancelLike | None],
    caps: DelegationBudgetCaps,
) -> SubAgentRuntime:
    """Create a ``SubAgentRuntime`` with effective budget caps and linked cancellation."""
    cancel_event, eff_cost_usd, eff_tokens = resolve_effective_runtime_controls(cancel_box, caps)
    runtime = runtime_cls(
        role=spec.role,
        task=spec.task,
        context=spec.context,
        tool_registry=spec.tool_registry,
        llm_client=spec.llm_client,
        model=spec.model,
        on_event=spec.on_event,
        cost_tracker=spec.cost_tracker,
        max_cost_usd=eff_cost_usd,
        max_tokens=eff_tokens,
        max_cost_per_turn=caps.max_cost_per_turn,
        max_tokens_per_turn=caps.max_tokens_per_turn,
    )
    runtime.attach_cancel_event(cancel_event)
    return runtime


def attach_delegation_cancel_event(
    registry: ToolRegistry, cancel_event: _CancelLike | None
) -> None:
    """Bind *cancel_event* onto the delegation tool handlers registered in *registry*."""
    tools = getattr(registry, "_tools", None)
    if not isinstance(tools, dict):
        return
    for name in ("delegate_task", "delegate_parallel_tasks"):
        handler = tools.get(name)
        box = getattr(handler, "_hachi_cancel_box", None)
        if isinstance(box, list) and box:
            box[0] = cancel_event


def _invoke_single_task(
    single_fn: Callable[..., str],
    task_spec: dict[str, Any],
    override: _BatchOverride,
) -> str:
    """Invoke *single_fn* under *override*, forwarding optional fields when supported."""
    role = str(task_spec.get("role", "researcher"))
    task = str(task_spec.get("task", ""))
    context = str(task_spec.get("context", ""))
    with active_batch_override(override):
        if getattr(single_fn, "_hachi_delegate_task", False):
            raw_targets = task_spec.get("write_targets")
            write_targets = list(raw_targets) if isinstance(raw_targets, list) else None
            raw_model = task_spec.get("model")
            model = str(raw_model) if isinstance(raw_model, str) and raw_model else None
            return single_fn(role, task, context, write_targets=write_targets, model=model)
        return single_fn(role, task, context)


def _wait_for_batch(
    futures: list[Future[str]],
    *,
    timeout_sec: float,
    parent_cancel: _CancelLike | None,
    batch_cancel: threading.Event,
) -> tuple[set[Future[str]], bool]:
    """Wait for *futures* while polling *parent_cancel* and enforcing *timeout_sec*."""
    pending: set[Future[str]] = set(futures)
    done: set[Future[str]] = set()
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    cancelled_by_parent = False

    while pending:
        if parent_cancel is not None and parent_cancel.is_set():
            cancelled_by_parent = True
            batch_cancel.set()
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            batch_cancel.set()
            break
        finished, pending = futures_wait(pending, timeout=min(_CANCEL_POLL_SLICE, remaining))
        done.update(finished)

    return done, cancelled_by_parent


def _collect_batch_results(
    entries: list[tuple[int, str, str, Future[str]]],
    done: set[Future[str]],
    *,
    timeout_sec: int,
    cancelled_by_parent: bool,
) -> list[dict[str, Any]]:
    """Build ordered result dictionaries for completed, cancelled, or timed-out tasks."""
    results: list[dict[str, Any]] = [{}] * len(entries)
    for idx, role, task, fut in entries:
        if fut in done:
            exc = fut.exception()
            if exc is not None:
                results[idx] = {
                    "index": idx,
                    "role": role,
                    "task": task[:100],
                    "status": "error",
                    "output": f"Sub-agent error: {exc}",
                }
            else:
                output = fut.result()
                status = "cancelled" if "[CANCELLED]" in output else "ok"
                results[idx] = {
                    "index": idx,
                    "role": role,
                    "task": task[:100],
                    "status": status,
                    "output": output,
                }
        else:
            fut.cancel()
            if cancelled_by_parent:
                results[idx] = {
                    "index": idx,
                    "role": role,
                    "task": task[:100],
                    "status": "cancelled",
                    "output": "[CANCELLED] Parent turn was cancelled.",
                }
            else:
                results[idx] = {
                    "index": idx,
                    "role": role,
                    "task": task[:100],
                    "status": "timeout",
                    "output": (
                        f"Sub-agent did not complete within {timeout_sec}s. "
                        "Consider breaking the task into smaller steps."
                    ),
                }
    return results


def build_parallel_delegation_handler(
    single_fn: Callable[..., str],
    *,
    on_event: Callable[..., None] | None = None,
    cost_tracker: _CostTrackerLike | None = None,
    caps: DelegationBudgetCaps | None = None,
    cancel_box: list[_CancelLike | None] | None = None,
) -> Callable[..., str]:
    """Create the ``delegate_parallel_tasks`` handler sharing *single_fn*'s isolation."""
    effective_caps = caps or DelegationBudgetCaps()
    shared_cancel_box: list[_CancelLike | None] = cancel_box if cancel_box is not None else [None]

    def delegate_parallel_tasks(
        tasks: list[dict[str, Any]],
        timeout_sec: int = _PARALLEL_DEFAULT_TIMEOUT,
    ) -> str:
        """Run up to 3 sub-agent tasks in parallel and return all results."""
        if not tasks:
            return json.dumps({"results": [], "message": "No tasks provided."})

        items = tasks[:10]
        if on_event:
            on_event(
                "delegation_parallel_start",
                {"count": len(items), "roles": [t.get("role", "?") for t in items]},
            )

        parent_cancel = shared_cancel_box[0] if shared_cancel_box else None
        batch_cancel = threading.Event()
        child_cancel = _CompositeCancelToken(batch_cancel, parent=parent_cancel)
        eff_cost, eff_tokens = anchor_shared_budget_caps(cost_tracker, effective_caps)
        override = _BatchOverride(
            cancel_event=child_cancel,
            max_cost_usd=eff_cost,
            max_tokens=eff_tokens,
        )

        entries: list[tuple[int, str, str, Future[str]]] = []
        pool = ThreadPoolExecutor(
            max_workers=min(_PARALLEL_MAX_WORKERS, len(items)),
            thread_name_prefix="hachi-subagent",
        )
        try:
            for idx, task_spec in enumerate(items):
                role = str(task_spec.get("role", "researcher"))
                task = str(task_spec.get("task", ""))
                fut: Future[str] = pool.submit(_invoke_single_task, single_fn, task_spec, override)
                entries.append((idx, role, task, fut))

            done, cancelled_by_parent = _wait_for_batch(
                [e[3] for e in entries],
                timeout_sec=timeout_sec,
                parent_cancel=parent_cancel,
                batch_cancel=batch_cancel,
            )
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        results = _collect_batch_results(
            entries,
            done,
            timeout_sec=timeout_sec,
            cancelled_by_parent=cancelled_by_parent,
        )
        ok_count = sum(1 for r in results if r.get("status") == "ok")
        if on_event:
            on_event(
                "delegation_parallel_complete",
                {"total": len(items), "ok": ok_count},
            )

        return json.dumps(
            {
                "results": results,
                "summary": f"{ok_count}/{len(items)} tasks completed successfully.",
            },
            indent=2,
        )

    delegate_parallel_tasks._hachi_cancel_box = shared_cancel_box  # type: ignore[attr-defined]
    return delegate_parallel_tasks
