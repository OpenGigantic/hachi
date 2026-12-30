"""RunState domain models for durable execution (Initiative D).

These are the pure data contracts; persistence lives in ``store.py``.
``resume_cursor`` is a TURN index (the number of turns completed before suspend),
not a mid-loop pointer.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hachi.core.events import now_iso


class RunStatus(StrEnum):
    """Lifecycle status of a durable run."""

    PENDING = "pending"
    RUNNING = "running"
    WAITING = "waiting"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class WaitKind(StrEnum):
    """The kind of condition a WAITING run is blocked on."""

    USER = "user"  # Human approval (generalises PendingApprovalRegistry)
    EVENT = "event"  # An EventBus event matching a pattern
    TIME = "time"  # A wall-clock timestamp (ISO-8601)
    WEBHOOK = "webhook"  # An inbound webhook POST (seam; not yet built)
    TOOL = "tool"  # Async tool completion (seam; not yet built)


class WaitCondition(BaseModel):
    """Describes what a WAITING run is blocked on."""

    kind: WaitKind
    key: str  # event pattern / approval id / ISO-8601 / webhook token
    created_at: str
    timeout_at: str | None = None


class ScheduledRun(BaseModel):
    """Which part of a conversation belongs to one run of a schedule, and what it has used.

    All runs of a schedule are saved in one conversation. A run that waits goes on with its
    own turns, and not with those of the other runs (BB-721).
    """

    model_config = ConfigDict(frozen=True)

    schedule_id: str
    turns: tuple[str, ...] = Field(default=(), description="Its turns so far, oldest first")
    request_tokens: int = Field(default=0, description="What it has used of the token ceiling")
    total_tokens: int = Field(default=0, description="All its tokens, which the caps count")
    cost_usd: float = Field(default=0.0, description="What it has cost, which the caps count")
    task_id: str = Field(default="", description="The waiting task that it goes on from")


class RunState(BaseModel):
    """Persisted state of a single durable run."""

    run_id: str
    session_id: str
    status: RunStatus
    wait: WaitCondition | None = None
    resume_cursor: int = Field(default=0, description="Turn index at which to resume")
    payload: dict[str, Any] = Field(default_factory=dict)
    detail: str = Field(default="", description="Why the last attempt didn't finish the task")
    updated_at: str

    @property
    def turn_id(self) -> str:
        """The turn that began to wait. It is empty for a run that 0.4.0 saved."""
        return str(self.payload.get("turn_id", ""))

    @property
    def scheduled(self) -> ScheduledRun | None:
        """The run of a schedule that this one carries on, or None for the task of a chat."""
        saved = self.payload.get("scheduled")
        return ScheduledRun.model_validate({**saved, "task_id": self.run_id}) if saved else None

    def moved_to(self, status: RunStatus, detail: str = "") -> RunState:
        """Return this run as it is from now on.

        Args:
            status: Its next status.
            detail: Why the last attempt didn't finish the task, if it didn't.
        """
        changed = {"status": status, "detail": detail, "updated_at": now_iso()}
        return self.model_copy(update=changed)


class RunStateView(BaseModel):
    """Public API projection of RunState (used as FastAPI response_model)."""

    run_id: str
    session_id: str
    status: str
    wait_kind: str | None = None
    wait_key: str | None = None
    wait_timeout_at: str | None = None
    resume_cursor: int = 0
    detail: str = ""
    updated_at: str

    @classmethod
    def from_run_state(cls, rs: RunState) -> RunStateView:
        """Project a RunState to a public view."""
        return cls(
            run_id=rs.run_id,
            session_id=rs.session_id,
            status=rs.status.value,
            wait_kind=rs.wait.kind.value if rs.wait else None,
            wait_key=rs.wait.key if rs.wait else None,
            wait_timeout_at=rs.wait.timeout_at if rs.wait else None,
            resume_cursor=rs.resume_cursor,
            detail=rs.detail,
            updated_at=rs.updated_at,
        )


class WakeRequest(BaseModel):
    """Body for POST /runs/{id}/wake."""

    result: dict[str, Any] = Field(default_factory=dict)
    source: str = "webhook"
