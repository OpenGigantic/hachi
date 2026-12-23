"""The schedules and the jobs of the in-process gateway runtime."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from hachi.cli.gateway_runtime._base import _RuntimeBase

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession


class _SchedulesMixin(_RuntimeBase):
    """Serves the schedules from the gateway's own service, with or without an open chat."""

    def start_schedules(self) -> None:
        """Start to run the schedules, once the gateway serves requests."""
        self._schedules.start()

    def list_schedules(self) -> list[dict[str, Any]]:
        """Return every schedule with its last runs."""
        return self._schedules.list_schedules()

    def cancel_schedule(self, schedule_id: str) -> dict[str, Any]:
        """Remove a schedule, and stop its run in progress."""
        return {"ok": self._schedules.cancel(schedule_id), "schedule_id": schedule_id}

    def toggle_schedule(self, schedule_id: str, enabled: bool) -> dict[str, Any]:
        """Turn a schedule on or off."""
        ok = self._schedules.set_enabled(schedule_id, enabled=enabled)
        return {"ok": ok, "schedule_id": schedule_id, "enabled": enabled}

    def run_schedule_now(self, schedule_id: str) -> dict[str, Any]:
        """Run a schedule now: in the chat that was opened first, or in a run of its own."""
        agent = self._first_agent()
        if agent is not None:
            return {"ok": agent.run_schedule_now(schedule_id), "schedule_id": schedule_id}
        problem = self._schedules.run_now(schedule_id)
        if problem is None:
            return {"ok": True, "schedule_id": schedule_id}
        return {"ok": False, "schedule_id": schedule_id, "detail": problem}

    def active_jobs(self) -> list[dict[str, Any]]:
        """Return the jobs in progress, scheduled runs first."""
        agent = self._first_agent()
        in_chat = agent.snapshot_active_jobs() if agent is not None else ()
        return [asdict(job) for job in (*self._schedules.active_jobs(), *in_chat)]

    def failed_jobs(self, limit: int) -> list[dict[str, Any]]:
        """Return the last failed jobs, oldest first."""
        agent = self._first_agent()
        in_chat = agent.snapshot_failed_jobs(limit=limit) if agent is not None else ()
        jobs = [*self._schedules.failed_jobs(limit), *in_chat]
        return [asdict(job) for job in sorted(jobs, key=lambda job: job.timestamp)[-limit:]]

    def _first_agent(self) -> AgentSession | None:
        with self._agents_lock:
            return next(iter(self._agents.values()), None)
