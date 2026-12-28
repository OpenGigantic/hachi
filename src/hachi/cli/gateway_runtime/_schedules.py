"""The schedules and the jobs of the in-process gateway runtime."""

from __future__ import annotations

from dataclasses import asdict
from operator import itemgetter
from typing import TYPE_CHECKING, Any

from hachi.cli.gateway_runtime._reports import _ReportsMixin

if TYPE_CHECKING:
    from hachi.gateway.session_view import SessionFilter


class _SchedulesMixin(_ReportsMixin):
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
        """Run a schedule now, in its own conversation."""
        problem = self._schedules.run_now(schedule_id)
        if problem is None:
            return {"ok": True, "schedule_id": schedule_id}
        return {"ok": False, "schedule_id": schedule_id, "detail": problem}

    def interrupt_session(self, session_id: str) -> dict[str, Any]:
        """Stop the session's turn, or the scheduled run that is saved in it."""
        is_run = self._schedules.stop_turn(session_id)
        answer = super().interrupt_session(session_id)
        return {"interrupted": True} if is_run else answer

    def delete_session_record(self, session_id: str) -> bool:
        """Delete a saved session, and stop the scheduled run that would write to it."""
        self._schedules.stop_turn(session_id, for_good=True)
        return super().delete_session_record(session_id)

    def note_job(self, name: str, payload: dict[str, Any]) -> None:
        """List a job of the gateway's own worker, which runs without an open chat."""
        self._schedules.note_job(name, payload)

    def active_jobs(self, may_see: SessionFilter) -> list[dict[str, Any]]:
        """Return the jobs in progress, first those of no chat. Every caller sees those."""
        scheduled = [asdict(job) for job in self._schedules.active_jobs()]
        return [*scheduled, *super().active_jobs(may_see)]

    def failed_jobs(self, limit: int, may_see: SessionFilter) -> list[dict[str, Any]]:
        """Return the last failures, scheduled runs included, oldest first."""
        scheduled = [asdict(job) for job in self._schedules.failed_jobs(limit)]
        jobs = [*scheduled, *super().failed_jobs(limit, may_see)]
        return sorted(jobs, key=itemgetter("timestamp"))[-limit:]
