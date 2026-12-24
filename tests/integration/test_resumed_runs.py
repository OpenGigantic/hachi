"""A task that waited goes on like a message in its conversation (BB-649)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime

import pytest

from hachi.cli.gateway_runtime import set_active_runtime
from hachi.core.runtime.job_handlers import handle_resume_run
from hachi.core.runtime.resume import HonestResumeError, resume_run
from hachi.core.runtime.state import RunState, RunStatus
from hachi.core.runtime.store import RunStateStore
from hachi.jobs.queue import JobPostponedError
from tests.integration.gateway_restarts import Gateway, World, run_gateway

_WAIT_SECONDS = 20.0


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with run_gateway() as running:
        set_active_runtime(running.runtime)
        yield running
        set_active_runtime(None)


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=2) as threads:
        yield threads


def test_a_new_setting_does_not_cut_off_a_resumed_task(
    world: World, gateway: Gateway, pool: ThreadPoolExecutor
) -> None:
    _session_with_waiting_task(gateway)
    world.model.hold = threading.Event()
    task = pool.submit(resume_run, "waiting", {"decision": "approved"})
    _wait_for_requests(world, 2)

    gateway.runtime.update_permissions({"tier": "guided"})
    world.model.hold.set()

    assert "approved" in task.result(_WAIT_SECONDS)
    assert "CANCELLED" not in task.result()


def test_a_task_that_wakes_while_hachi_stops_goes_on_waiting(gateway: Gateway) -> None:
    _session_with_waiting_task(gateway)
    gateway.runtime.begin_shutdown()

    with pytest.raises(HonestResumeError):
        resume_run("waiting", {"decision": "approved"})

    with closing(RunStateStore()) as store:
        run = store.get("waiting")
    assert run is not None
    assert run.status == RunStatus.WAITING


def _session_with_waiting_task(gateway: Gateway) -> str:
    """Open a conversation with one answer and a task that waits for a decision."""
    session = gateway.open_session()
    gateway.say(session, "First")
    now = datetime.now(UTC).isoformat()
    with closing(RunStateStore()) as store:
        store.upsert(
            RunState(run_id="waiting", session_id=session, status=RunStatus.WAITING, updated_at=now)
        )
    return session


def _wait_for_requests(world: World, count: int) -> None:
    waited = threading.Event()
    for _ in range(int(_WAIT_SECONDS / 0.02)):
        if len(world.model.requests) >= count:
            return
        waited.wait(0.02)
    raise AssertionError(f"the model got only {len(world.model.requests)} of {count} requests")


def test_a_task_whose_agent_cannot_start_is_tried_again_later(gateway: Gateway) -> None:
    """BB-716: three failed attempts within seconds lost the task."""
    _session_with_waiting_task(gateway)
    gateway.runtime.begin_shutdown()

    with pytest.raises(JobPostponedError):
        handle_resume_run("waiting", {"decision": "approved"})
