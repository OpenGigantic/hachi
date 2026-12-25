"""Resume logic for durable runs (A2 turn-granular resume).

resume_run() implements the A2 design:
1. Load RunState; guard WAITING→RUNNING (idempotent).
2. Load the session; replay durable transcript into a fresh MemoryManager.
3. Inject the wait result as a new user message.
4. Start a NEW turn (not mid-loop restart).
5. Transition RunState to COMPLETED, or back to WAITING if something cut the turn off.

If the infrastructure for full resume (session lookup, LLM client) is not
available in the current process context (e.g., CLI without gateway boot),
resume_run raises HonestResumeError so callers get a clear, explicit failure.
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, Any

from hachi.core.agent import TurnOutcome, read_ending
from hachi.core.events import RUN_RESUMED
from hachi.core.runtime.cancellation import stop_when_canceled
from hachi.core.runtime.state import RunState, RunStatus, ScheduledRun
from hachi.core.security import redact_secrets
from hachi.core.sessions import RESUMED_TASK, SessionStore

if TYPE_CHECKING:
    from hachi.core.runtime.store import RunStateStore

logger = logging.getLogger(__name__)

_DONE_MEANWHILE = "Don't repeat what this conversation shows as done since the task began to wait."
_CUT_OFF_BEFORE = (
    "An earlier attempt to carry on was cut off, and it may have done a part of the task. "
    "Check what is already done before you repeat a step."
)


class HonestResumeError(Exception):
    """Raised when resume cannot be wired end-to-end in the current context.

    This is the explicit-failure path: callers should surface this message to the
    operator rather than silently swallowing it.

    Attributes:
        retry_seconds: How long to wait before the next try. Nothing of the task was started.
    """

    def __init__(self, reason: str, retry_seconds: float = 60.0) -> None:
        """Say why no turn could start, and how long to wait before the next try."""
        super().__init__(reason)
        self.retry_seconds = retry_seconds


def resume_run(run_id: str, result: dict[str, Any], retry_of: str = "") -> str:
    """Carry on a run that waits, in its own conversation, with *result* as what it waited for.

    Hachi starts each attempt because of one wake, and never repeats one by itself: a turn
    that was cut off can have done a part of the task. Such a run waits again, and its
    ``detail`` says why.

    Args:
        run_id: The durable run identifier.
        result: The wake payload (e.g., ``{"decision": "approved"}``).
        retry_of: The ``updated_at`` of the run when it was woken, if an earlier attempt had
            been cut off. Without it, only a first attempt starts.

    Returns:
        The reply of the turn, or a text that starts with ``no-op`` if none was started.

    Raises:
        HonestResumeError: When no turn could start in this process, for example because
            Hachi is stopping. The run still waits.
        KeyError: When no RunState is found for *run_id*.
    """
    from hachi.core.runtime.store import RunStateStore

    store_cm = (
        contextlib.closing(RunStateStore())
        if isinstance(RunStateStore, type)
        else contextlib.nullcontext(RunStateStore())
    )
    with store_cm as store:
        return _carry_on(store, run_id, result, retry_of)


def _carry_on(store: RunStateStore, run_id: str, result: dict[str, Any], retry_of: str) -> str:
    """Do what ``resume_run`` describes, with an open *store*."""
    run = store.get(run_id)
    if run is None:
        raise KeyError(f"No RunState found for run_id={run_id!r}")
    no_op = f"no-op: status is {run.status.value}"
    if cancel_in_closed_chat(store, run):
        return "no-op: its chat was closed"
    if run.status != RunStatus.WAITING or (run.detail and run.updated_at != retry_of):
        logger.info("resume_run: run %r is %r; skipping", run_id, run.status.value)
        store.put_back_lost_runs()  # A job comes back here when its process crashed.
        return no_op

    running = run.moved_to(RunStatus.RUNNING)
    with store.carriers.hold(run_id):
        if not store.replace(run, running):
            return no_op
        try:
            with stop_when_canceled(store, run_id):
                reply = _do_resume(run.session_id, _wake_message(run, result), run.scheduled)
        except HonestResumeError:
            store.replace(running, run)
            if cancel_in_closed_chat(store, run):
                return "no-op: its chat was closed"
            raise
        except Exception as exc:  # A boundary: the turn can fail in any way.
            logger.exception("resume_run: the turn of run %r failed", run_id)
            detail = redact_secrets(str(exc) or type(exc).__name__)[0]
            ended, reply = run.moved_to(RunStatus.WAITING, detail), f"failed: {detail}"
        else:
            ended = _state_after(run, reply)
        store.replace(running, ended)
        cancel_in_closed_chat(store, ended)

    _try_emit(RUN_RESUMED, {"run_id": run_id, "session_id": run.session_id})
    return reply


def can_resume(session_id: str | None) -> bool:
    """Return whether this process is the one that carries on the tasks of a conversation.

    Every Hachi on a home takes jobs from the same queue. One that serves no chats can't
    carry on a task, and another one that has the chat open would never learn what happened.

    Args:
        session_id: The conversation, or None when the job doesn't name it.
    """
    from hachi.cli.gateway_runtime import active_runtime, may_continue_task

    if not session_id:
        return True
    runtime = active_runtime()
    return runtime is not None and may_continue_task(runtime, session_id)


def cancel_in_closed_chat(store: RunStateStore, run: RunState) -> bool:
    """Cancel a run that waits if its chat was closed, which is final, and return whether it was.

    Nobody could read how the task goes on.

    Args:
        store: The store that has the run.
        run: The run as it was read.
    """
    if run.status != RunStatus.WAITING:
        return False
    sessions = SessionStore()
    try:
        saved = sessions.links.find(run.session_id)
    finally:
        sessions.shutdown()
    if saved is None or not saved.is_closed:
        return False
    store.replace(run, run.moved_to(RunStatus.CANCELLED, "Its chat was closed."))
    return True


def _state_after(run: RunState, reply: str) -> RunState:
    """Return *run* as it is after a turn that ended with *reply*."""
    ending = read_ending(reply)
    if ending.outcome in {TurnOutcome.FINISHED, TurnOutcome.SUSPENDED}:
        return run.moved_to(RunStatus.COMPLETED)
    return run.moved_to(RunStatus.WAITING, ending.cause)


def _wake_message(run: RunState, result: dict[str, Any]) -> str:
    satisfied = f"{RESUMED_TASK}Wait condition satisfied. Result: {result}"
    message = f"{satisfied}\n{_DONE_MEANWHILE}"
    return f"{message}\n{_CUT_OFF_BEFORE}" if run.detail else message


def _do_resume(session_id: str, message: str, scheduled: ScheduledRun | None) -> str:
    """Internal: find or rehydrate the gateway session and start a new turn.

    ``continue_task`` runs the turn like a message in the conversation, and
    starts its agent from the saved transcript if the gateway was restarted.
    The run of a schedule goes on in an agent of its own.

    No-runtime path: no active runtime is attached (standalone CLI) →
    ``HonestResumeError`` so callers get a clear, explicit failure.
    """
    # Resolve the runtime the running gateway serves (set when the gateway starts).
    try:
        from hachi.cli.gateway_runtime import active_runtime, continue_task

        runtime = active_runtime()
    except ImportError as exc:
        raise HonestResumeError(
            "resume_run: hachi.cli.gateway_runtime not available in current context. "
            "Start the gateway server to enable suspend/resume."
        ) from exc
    if runtime is None:
        raise HonestResumeError(
            "resume_run: no active in-process runtime "
            f"(_ACTIVE_RUNTIME is None) for session_id={session_id!r}. "
            "Cold-start resume requires a running gateway (--runtime flag). "
            "Trigger via POST /runs/{run_id}/wake after starting the gateway."
        )

    response: str | None = continue_task(runtime, session_id, message, scheduled)
    if response is None:
        raise HonestResumeError(
            f"resume_run: cold-start rehydration failed for session_id={session_id!r}. "
            "Hachi may be stopping, the transcript may be empty, or the agent boot may "
            "have errored. "
            "Check gateway logs for details."
        )
    return response


def _try_emit(event_name: str, payload: dict[str, Any]) -> None:
    """Best-effort event emission; never raises."""
    try:
        bus = _get_process_bus()
        if bus is not None:
            from hachi.core.events import RuntimeEvent, now_iso

            bus.publish(RuntimeEvent(name=event_name, payload=payload, timestamp=now_iso()))
    except Exception:
        logger.debug("_try_emit: failed to emit %r; skipping", event_name, exc_info=True)


def _get_process_bus() -> Any:
    """Return the process-level EventBus singleton, or None."""
    try:
        from hachi.gateway.shared_services import ProcessSharedServices

        shared = ProcessSharedServices.instance()
        if shared is not None and hasattr(shared, "event_bus"):
            return shared.event_bus
    except Exception:
        pass
    return None
