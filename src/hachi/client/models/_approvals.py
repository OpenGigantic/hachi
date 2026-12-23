"""Cockpit models for pending approvals and the permission audit log."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from hachi.client.models._time_labels import _format_ts
from hachi.core.display import EMPTY_VALUE


def _derive_risk(operation: str, tool: str) -> Literal["low", "medium", "high"]:
    combined = f"{operation} {tool}".lower()
    _high = r"shell|network|delete|rm |exec|subprocess|send_email|post|write_file|trash"
    if re.search(_high, combined):
        return "high"
    if re.search(r"write|update|patch|modify|create|upload|send", combined):
        return "medium"
    return "low"


# The icon for an approval: the first pattern that matches its operation and tool wins.
_APPROVAL_ICONS = (
    (r"mail|email|gmail", "mail"),
    (r"shell|exec|terminal|command", "terminal"),
    (r"file|read|write|patch", "file"),
    (r"network|http|fetch|url|api", "globe"),
    (r"delete|rm |trash|remove", "trash"),
    (r"calendar", "calendar"),
    (r"slack|message|chat", "message-square"),
    (r"search", "search"),
)


def _derive_icon_approval(operation: str, tool: str) -> str:
    combined = f"{operation} {tool}".lower()
    return next(
        (icon for pattern, icon in _APPROVAL_ICONS if re.search(pattern, combined)), "shield"
    )


@dataclass(frozen=True, slots=True)
class Approval:
    """Pending permission request (GET /approvals)."""

    id: str  # gateway request_id (str, not numeric like TS)
    icon: str
    request: str
    why: str
    action: str
    op: str
    policy: str
    touches: tuple[str, ...]
    risk: Literal["low", "medium", "high"]
    scope: str
    expires_at: int
    total_ms: int

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Approval:
        operation = d.get("operation") or "unknown"
        tool = d.get("tool") or ""
        target = d.get("target") or ""
        return cls(
            id=d.get("request_id") or "",
            icon=_derive_icon_approval(operation, tool),
            request=tool or operation,
            why=d.get("reason") or "Hachi needs this to continue",
            action=f"{tool or operation} → {target}",
            op=operation,
            policy=d.get("policy_summary") or "asks first",
            touches=(target,) if target else (),
            risk=_derive_risk(operation, tool),
            scope=operation,
            expires_at=0,
            total_ms=0,
        )


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Permission audit log entry (GET /permissions/audit)."""

    ts: str
    op: str
    target: str
    policy: str
    decision: str  # "allowed" | "allowed once" | "declined" | "automatic" | passthrough

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> AuditEntry:
        raw_decision = d.get("decision") or "automatic"
        decision_map = {
            "approve": "allowed",
            "allowed": "allowed",
            "allow_once": "allowed once",
            "allowed once": "allowed once",
            "deny": "declined",
            "declined": "declined",
            "automatic": "automatic",
        }
        decision = decision_map.get(raw_decision, raw_decision)
        return cls(
            ts=_format_ts(d["timestamp"]) if d.get("timestamp") else EMPTY_VALUE,
            op=d.get("operation") or d.get("tool") or "unknown",
            target=d.get("target") or "",
            policy=d.get("reason") or d.get("operation") or "",
            decision=decision,
        )
