"""Cockpit models for sub-agents, runtime events, tool calls, and gateway health."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

from hachi.client.models._time_labels import _UNREADABLE_TIMESTAMP, _format_ts, _parse_iso
from hachi.core.display import EMPTY_VALUE


@dataclass(frozen=True, slots=True)
class AgentRow:
    """Sub-agent report entry (GET /subagents/reports)."""

    role: str
    task: str
    status: Literal["working", "done", "pending"]
    outcome: str
    tokens: int

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> AgentRow:
        status_map: dict[str, Literal["working", "done", "pending"]] = {
            "running": "working",
            "active": "working",
            "working": "working",
            "completed": "done",
            "done": "done",
            "success": "done",
            "idle": "pending",
            "pending": "pending",
            "waiting": "pending",
        }
        return cls(
            role=d.get("role") or "agent",
            task=d.get("summary") or EMPTY_VALUE,
            status=status_map.get(d.get("status") or "", "pending"),
            outcome=d.get("summary") or d.get("status") or EMPTY_VALUE,
            tokens=0,
        )


@dataclass(frozen=True, slots=True)
class ActivityEvent:
    """Runtime event adapted for the activity lens."""

    t: str
    type: str
    d: str
    lvl: Literal["ok", "info", "warn", "error", "muted"]

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> ActivityEvent:
        name = d.get("name") or ""
        payload = d.get("payload") or {}
        detail = (
            payload.get("text")
            or payload.get("summary")
            or payload.get("name")
            or payload.get("detail")
            or ""
        )
        if re.search(r"error|fail", name):
            lvl: Literal["ok", "info", "warn", "error", "muted"] = "error"
        elif re.search(r"warn", name):
            lvl = "warn"
        elif name.startswith("tool."):
            lvl = "info"
        else:
            lvl = "muted"
        return cls(
            t=_format_ts(d.get("timestamp")),
            type=name or "event",
            d=str(detail),
            lvl=lvl,
        )


@dataclass(frozen=True, slots=True)
class ToolCallRow:
    """Tool call derived from paired started/completed runtime events."""

    tool: str
    inp: str
    out: str
    dur: str
    ts: str

    @classmethod
    def from_events(cls, events: list[dict[str, Any]]) -> list[ToolCallRow]:
        """Return a row for each `tool.call.started` event, as the web UI's `adaptToolCalls` does.

        Each `tool.call.completed` event finishes the earliest unfinished call to the
        same tool, as the engine's read model pairs them (BB-183).
        A completion with no unfinished call adds no row.
        """
        started: list[tuple[str, object, str]] = []
        completions: list[dict[str, Any] | None] = []
        unfinished: dict[str, deque[int]] = {}
        for event in events:
            name = event.get("name") or ""
            payload = event.get("payload") or {}
            if name == "tool.call.started":
                tool = payload.get("name") or "unknown"
                unfinished.setdefault(tool, deque()).append(len(started))
                started.append(
                    (tool, payload.get("input") or str(payload), event.get("timestamp") or "")
                )
                completions.append(None)
            elif name == "tool.call.completed":
                waiting = unfinished.get(payload.get("name") or "")
                if waiting:
                    completions[waiting.popleft()] = event
        return [
            cls._from_pair(tool, inp, started_at, completion)
            for (tool, inp, started_at), completion in zip(started, completions, strict=True)
        ]

    @classmethod
    def _from_pair(
        cls, tool: str, inp: object, started_at: str, completion: dict[str, Any] | None
    ) -> ToolCallRow:
        payload = (completion or {}).get("payload") or {}
        out = payload.get("result_preview") or payload.get("detail") or EMPTY_VALUE
        dur = EMPTY_VALUE
        if completion and started_at:
            dur = _duration_label(started_at, completion.get("timestamp") or "")
        return cls(tool=tool, inp=str(inp), out=str(out), dur=dur, ts=_format_ts(started_at))


def _duration_label(started_at: str, completed_at: str) -> str:
    """Return the time from one ISO 8601 timestamp to a later one, in ms under a second.

    Returns `EMPTY_VALUE` when either timestamp is unreadable or the second is earlier.
    """
    try:
        start = _parse_iso(started_at)
        diff_ms = int((_parse_iso(completed_at) - start).total_seconds() * 1000)
    except _UNREADABLE_TIMESTAMP:
        return EMPTY_VALUE
    if diff_ms < 0:
        return EMPTY_VALUE
    return f"{diff_ms}ms" if diff_ms < 1000 else f"{diff_ms / 1000:.1f}s"


@dataclass(frozen=True, slots=True)
class HealthStatus:
    """Health response (GET /health)."""

    status: str
    service: str
    protocol_version: str
    time: str

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> HealthStatus:
        return cls(
            status=d.get("status") or "unknown",
            service=d.get("service") or "",
            protocol_version=d.get("protocol_version") or "",
            time=d.get("time") or "",
        )
