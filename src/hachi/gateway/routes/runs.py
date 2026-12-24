"""The ``/runs`` routes: list, read, wake, and delete durable runs."""

from __future__ import annotations

import contextlib
import secrets
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import anyio
from fastapi import APIRouter, HTTPException, Query, Request, params

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.run_wakes import wake_job

if TYPE_CHECKING:
    from hachi.core.runtime.state import RunState
    from hachi.core.runtime.store import RunStateStore


def build_runs_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    _check_session_ownership: Callable[[str, str | None], None],
) -> APIRouter:
    """Build the runs router, with its handlers bound to what create_gateway_app passes in."""
    runs_router = APIRouter(prefix="/runs", tags=["runs"], dependencies=protected_dependencies)

    def _check_run_ownership(run_session_id: str, caller_hash: str | None) -> None:
        """H6: apply the same owner filter that ``/sessions`` already enforces.

        A durable run belongs to whichever session created it. Reuse
        ``_check_session_ownership`` against ``run.session_id`` so a caller who
        doesn't own the run's session gets the identical 403 policy (NULL owner /
        no-auth mode = allowed, for backward compat with legacy/ownerless runs).
        """
        _check_session_ownership(run_session_id, caller_hash)

    _add_read_routes(runs_router, control_plane, _require_auth, _check_run_ownership)
    _add_control_routes(runs_router, control_plane, _require_auth, _check_run_ownership)
    return runs_router


def _read_run(store: RunStateStore, run_id: str) -> RunState:
    """Return a run, which waits again if the process that carried it on is gone."""
    from hachi.core.runtime.state import RunStatus

    run = store.get(run_id)
    if run is not None and run.status == RunStatus.RUNNING and store.put_back_lost_runs():
        run = store.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found")
    return run


def _stop_turn(control_plane: GatewayControlPlane, run: RunState, caller_hash: str | None) -> None:
    """Stop the turn of a run that was canceled, because it would go on and cost money.

    Args:
        control_plane: Knows the chat of the run.
        run: The run as it was before. It has a turn only if it was running.
        caller_hash: The digest of the caller's token, if the gateway uses one.
    """
    from hachi.core.runtime.state import RunStatus

    if run.status is not RunStatus.RUNNING:
        return
    sessions = control_plane.saved_sessions
    chat = sessions.message_target(run.session_id, caller_hash) if sessions else run.session_id
    control_plane.interrupt(chat)


def _add_read_routes(
    runs_router: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_run_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that list runs and read one."""

    @runs_router.get("", summary="List recent durable runs")
    async def get_runs(request: Request, limit: int = Query(default=100, ge=1, le=500)) -> Any:
        """Return recent durable runs across all sessions the caller owns, newest first."""
        from hachi.core.runtime.state import RunStateView, RunStatus
        from hachi.core.runtime.store import RunStateStore

        caller_hash = _require_auth(request)

        def _load_runs() -> list[Any]:
            with contextlib.closing(RunStateStore()) as store:
                items = store.list_all(limit=limit)
                if any(r.status == RunStatus.RUNNING for r in items) and store.put_back_lost_runs():
                    items = store.list_all(limit=limit)
            if caller_hash is not None:
                control_plane.refresh_session_owners()
            return items

        runs = await anyio.to_thread.run_sync(_load_runs)
        if caller_hash is not None:
            runs = [
                r
                for r in runs
                if (owner := control_plane.get_session_owner(r.session_id)) is None
                or secrets.compare_digest(owner, caller_hash)
            ]
        return {"runs": [RunStateView.from_run_state(r).model_dump() for r in runs]}

    @runs_router.get("/{run_id}", summary="Get a durable run by ID")
    async def get_run(run_id: str, request: Request) -> Any:
        """Return a single RunState by run_id.  404 if not found."""
        from hachi.core.runtime.state import RunStateView
        from hachi.core.runtime.store import RunStateStore

        caller_hash = _require_auth(request)

        def _load_and_check() -> dict[str, object]:
            with contextlib.closing(RunStateStore()) as store:
                run = _read_run(store, run_id)
            _check_run_ownership(run.session_id, caller_hash)
            view: dict[str, object] = RunStateView.from_run_state(run).model_dump()
            return view

        return await anyio.to_thread.run_sync(_load_and_check)


async def _dispatch_wake(
    control_plane: GatewayControlPlane, run: RunState, result_payload: dict[str, Any]
) -> None:
    """Enqueue a durable ``resume_run`` job when a queue is wired, else resume inline."""
    from hachi.gateway.shared_services import resolve_wake_job_queue

    job = wake_job(run, result_payload)
    job_queue = resolve_wake_job_queue(control_plane)
    if job_queue is not None:
        await anyio.to_thread.run_sync(lambda: job_queue.enqueue(job))
        return

    from hachi.core.runtime.resume import resume_run

    retry = filter(None, [job.payload.get("retry_of")])
    await anyio.to_thread.run_sync(lambda: resume_run(run.run_id, result_payload, *retry))


def _add_control_routes(
    runs_router: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_run_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that wake a run and delete one."""

    @runs_router.post("/{run_id}/wake", summary="Wake a WAITING run")
    async def post_run_wake(
        run_id: str, request: Request, body: dict[str, Any] | None = None
    ) -> Any:
        """Wake a WAITING run by resolving its wait condition.

        The run goes on in its own conversation, with ``result`` as what it waited for, and
        is ``completed`` when that turn has finished. If something cuts the turn off, such as
        a stop, a spending limit, a failed model call, or a crash, the run is ``waiting``
        again and its ``detail`` says why. Hachi doesn't repeat it by itself, because the
        turn can have done a part of the task. Wake the run once more to go on: the model
        is then told to check what is already done.

        Enqueues a durable ``resume_run`` job on the process-level job queue
        (ADR-0004) when wired, falling back to inline execution in bare
        control-plane test harnesses.

        A run that waits for a time needs no wake: it goes on then, or at the next start of
        Hachi if that is later.

        If several Hachi share a home, the one that has the chat open carries on the task.
        If none has, any of them does it that serves chats.

        Returns ``{"status": "waking", "run_id": "..."}``. If the run is not WAITING,
        returns 409. Closing a chat is final, so the wake of a task in a closed chat gets a
        409 too, and cancels the run.
        """
        from hachi.core.runtime.resume import cancel_in_closed_chat
        from hachi.core.runtime.state import RunStatus
        from hachi.core.runtime.store import RunStateStore
        from hachi.core.runtime.waits import get_wait_registry

        body = body or {}
        result_payload: dict[str, Any] = body.get("result", {}) if isinstance(body, dict) else {}
        source: str = body.get("source", "webhook") if isinstance(body, dict) else "webhook"

        caller_hash = _require_auth(request)

        def _load_waiting_run() -> RunState:
            with contextlib.closing(RunStateStore()) as store:
                run = _read_run(store, run_id)
                _check_run_ownership(run.session_id, caller_hash)
                if cancel_in_closed_chat(store, run):
                    raise HTTPException(
                        status_code=409,
                        detail=f"Run {run_id!r} can't go on, because its chat was closed.",
                    )
            return run

        run = await anyio.to_thread.run_sync(_load_waiting_run)
        if run.status != RunStatus.WAITING:
            raise HTTPException(
                status_code=409,
                detail=f"Run {run_id!r} is {run.status.value!r}, not 'waiting'",
            )

        # Resolve via WaitConditionRegistry (idempotent)
        registry = get_wait_registry()
        wake_key = run.wait.key if run.wait else run_id
        registry.resolve(wake_key, result_payload)

        try:
            await _dispatch_wake(control_plane, run, result_payload)
        except Exception as resume_exc:
            raise HTTPException(
                status_code=503,
                detail=f"Resume failed: {resume_exc}",
            ) from resume_exc

        return {"status": "waking", "run_id": run_id, "source": source}

    @runs_router.delete("/{run_id}", summary="Cancel a durable run")
    async def delete_run(run_id: str, request: Request) -> Any:
        """Cancel a durable run: set its status, disarm its wait, and stop the turn it is in.

        Idempotent: cancelling an already-terminal run returns 200 with the
        current status.
        """
        from hachi.core.runtime.state import RunStatus
        from hachi.core.runtime.store import RunStateStore
        from hachi.core.runtime.waits import get_wait_registry

        caller_hash = _require_auth(request)

        def _cancel_run() -> dict[str, Any]:
            with contextlib.closing(RunStateStore()) as store:
                run = _read_run(store, run_id)
                _check_run_ownership(run.session_id, caller_hash)

                terminal = {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
                if run.status in terminal:
                    return {
                        "run_id": run_id,
                        "status": run.status.value,
                        "note": "already terminal",
                    }

                get_wait_registry().disarm(run_id)
                if not store.replace(run, run.moved_to(RunStatus.CANCELLED)):
                    raise HTTPException(
                        status_code=409, detail=f"Run {run_id!r} just changed. Look at it again."
                    )
                _stop_turn(control_plane, run, caller_hash)
                return {"run_id": run_id, "status": RunStatus.CANCELLED.value}

        return await anyio.to_thread.run_sync(_cancel_run)
