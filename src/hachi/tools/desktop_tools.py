"""Opt-in LLM-callable macOS desktop vision tools.

Exposes four tools on :class:`~hachi.core.agent.ToolRegistry`:

- ``desktop_list_windows`` (read-only; lists visible windows and active displays)
- ``desktop_observe`` (read-only; captures a window or approved full-display frame)
- ``desktop_act`` (side-effecting; executes one validated action with ADR-0011 receipts)
- ``desktop_stop`` (halts the desktop session and releases held inputs)

Tools are disabled in the ``sandbox`` permission tier and require an explicitly
constructed :class:`~hachi.core.devices.DesktopVisionSession` with a caller-approved
:class:`~hachi.core.devices.DesktopApprovalScope`.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from hachi.core.devices import (
    DesktopActionReceipt,
    DesktopObserveRequest,
    DesktopStepProposal,
    DesktopVisionError,
    DesktopVisionObservation,
    DesktopVisionSession,
    InMemoryReceiptSink,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.agent import ToolRegistry

_BLOCKED_TIERS = {"sandbox"}

DESKTOP_LIST_WINDOWS_SCHEMA: dict[str, Any] = {
    "name": "desktop_list_windows",
    "description": (
        "List visible macOS application windows and active displays so you can choose an "
        "approved target before observing or acting."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "owner_contains": {
                "type": "string",
                "description": "Optional case-insensitive app owner substring filter.",
            },
        },
        "required": [],
    },
}

DESKTOP_OBSERVE_SCHEMA: dict[str, Any] = {
    "name": "desktop_observe",
    "description": (
        "Capture a fresh screenshot of the active approved window (scope='window') or the full "
        "macOS display including Menu Bar and Dock (scope='display', requires opt-in approval). "
        "Returns a one-use observation token and pixel dimensions for desktop_act."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "scope": {
                "type": "string",
                "enum": ["window", "display"],
                "description": "Capture the attached window or the full display.",
            },
            "display_id": {
                "type": "integer",
                "description": "Optional macOS display id when scope='display'.",
            },
            "max_dimension": {
                "type": "integer",
                "description": "Longest-edge pixel cap (default 1280 window, 1440 display).",
            },
        },
        "required": [],
    },
}

DESKTOP_ACT_SCHEMA: dict[str, Any] = {
    "name": "desktop_act",
    "description": (
        "Perform one verified desktop action bound to the latest observation token: click, "
        "double_click, right_click, drag, scroll, type_text, paste_text, hotkey, or switch_window. "
        "Every call records an ADR-0011 action receipt."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "click",
                    "double_click",
                    "right_click",
                    "drag",
                    "scroll",
                    "type_text",
                    "paste_text",
                    "hotkey",
                    "switch_window",
                ],
                "description": "Desktop action to perform.",
            },
            "observation": {
                "type": "string",
                "description": (
                    "One-use observation UUID from desktop_observe (omitted for switch_window)."
                ),
            },
            "x": {"type": "number", "description": "Picture-pixel X coordinate."},
            "y": {"type": "number", "description": "Picture-pixel Y coordinate."},
            "to_x": {"type": "number", "description": "Drag destination pixel X."},
            "to_y": {"type": "number", "description": "Drag destination pixel Y."},
            "delta_x": {"type": "integer", "description": "Horizontal scroll pixels."},
            "delta_y": {"type": "integer", "description": "Vertical scroll pixels."},
            "text": {"type": "string", "description": "Text for type_text or paste_text."},
            "combo": {"type": "string", "description": "Hotkey chord such as 'cmd+s' or 'return'."},
            "pid": {"type": "integer", "description": "Target app PID for switch_window."},
            "window_id": {"type": "integer", "description": "Target window id for switch_window."},
            "verify_visual_change": {
                "type": "boolean",
                "description": "Whether click must observe a visual repaint (default false).",
            },
            "reason": {
                "type": "string",
                "description": "Short explanation recorded in the receipt.",
            },
        },
        "required": ["action"],
    },
}

DESKTOP_STOP_SCHEMA: dict[str, Any] = {
    "name": "desktop_stop",
    "description": (
        "Immediately halt the active desktop vision session, release held mouse buttons and "
        "modifier keys, and block further actions."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "Optional reason for stopping."},
        },
        "required": [],
    },
}


def _tier_blocked(gate: object | None) -> str | None:
    if gate is None:
        return None
    tier = getattr(gate, "tier", None)
    return str(tier) if tier in _BLOCKED_TIERS else None


def _json_error(code: str, message: str, *, receipt: DesktopActionReceipt | None = None) -> str:
    payload: dict[str, object] = {"ok": False, "code": code, "error": message}
    if receipt is not None:
        payload["receipt_id"] = receipt.receipt_id
        payload["effect_status"] = receipt.effect_status
    return json.dumps(payload, separators=(",", ":"))


def _json_receipt(receipt: DesktopActionReceipt) -> str:
    return json.dumps(
        {
            "ok": True,
            "receipt_id": receipt.receipt_id,
            "operation": receipt.operation,
            "effect_status": receipt.effect_status,
            "verification_status": receipt.verification.status,
            "dispatch_ms": round(receipt.dispatch_ms, 2),
        },
        separators=(",", ":"),
    )


def _latest_receipt(session: DesktopVisionSession) -> DesktopActionReceipt | None:
    sink = session.receipt_sink
    if isinstance(sink, InMemoryReceiptSink) and sink.receipts:
        return sink.receipts[-1]
    return None


def _make_list_windows(
    session: DesktopVisionSession,
    gate: object | None,
) -> Callable[..., str]:
    def desktop_list_windows(owner_contains: str | None = None) -> str:
        tier = _tier_blocked(gate)
        if tier is not None:
            return _json_error("permission.denied", f"Desktop tools are disabled in '{tier}' tier.")
        try:
            windows = session.list_windows(owner_contains=owner_contains)
            displays = session.list_displays()
        except DesktopVisionError as exc:
            return _json_error(exc.code, exc.detail)
        return json.dumps(
            {
                "ok": True,
                "windows": [w.model_dump() for w in windows],
                "displays": [d.model_dump() for d in displays],
            },
            separators=(",", ":"),
        )

    return desktop_list_windows


def _make_observe(
    session: DesktopVisionSession,
    gate: object | None,
    last_obs: dict[UUID, DesktopVisionObservation],
) -> Callable[..., str]:
    def desktop_observe(
        scope: Literal["window", "display"] = "window",
        display_id: int | None = None,
        max_dimension: int | None = None,
    ) -> str:
        tier = _tier_blocked(gate)
        if tier is not None:
            return _json_error("permission.denied", f"Desktop tools are disabled in '{tier}' tier.")
        default_cap = 1440 if scope == "display" else 1280
        req = DesktopObserveRequest(
            mode="warm_stream",
            image_format="jpeg",
            max_dimension=max_dimension or default_cap,
            display_id=display_id,
        )
        try:
            obs = session.observe_display(req) if scope == "display" else session.observe(req)
        except DesktopVisionError as exc:
            return _json_error(exc.code, exc.detail)
        last_obs.clear()
        last_obs[obs.observation] = obs
        return json.dumps(
            {
                "ok": True,
                "scope": scope,
                "observation": str(obs.observation),
                "frame_generation": obs.frame_generation,
                "image_path": obs.image_path,
                "image_width": obs.image_width,
                "image_height": obs.image_height,
                "image_bytes": obs.image_bytes,
                "capture_ms": round(obs.capture_ms, 2),
                "encode_ms": round(obs.encode_ms, 2),
            },
            separators=(",", ":"),
        )

    return desktop_observe


def _dispatch_switch(session: DesktopVisionSession, args: dict[str, object]) -> str:
    pid = args.get("pid")
    window_id = args.get("window_id")
    if not isinstance(pid, int) or not isinstance(window_id, int):
        return _json_error(
            "desktop.invalid_request", "switch_window requires integer pid and window_id."
        )
    windows = session.list_windows()
    match = next((w for w in windows if w.pid == pid and w.window_id == window_id), None)
    if match is None:
        return _json_error(
            "desktop.wrong_window", f"No visible window found for pid={pid} wid={window_id}."
        )
    try:
        receipt = session.switch_window(match, reason=str(args.get("reason") or "Switch window"))
    except DesktopVisionError as exc:
        return _json_error(exc.code, exc.detail, receipt=_latest_receipt(session))
    return _json_receipt(receipt)


def _resolve_observation(
    kwargs: dict[str, object],
    last_obs: dict[UUID, DesktopVisionObservation],
) -> tuple[DesktopVisionObservation | None, str | None]:
    obs_raw = kwargs.get("observation")
    if not isinstance(obs_raw, str):
        return None, _json_error(
            "desktop.stale_observation",
            "Pass the observation UUID from desktop_observe.",
        )
    try:
        obs_id = UUID(obs_raw)
    except ValueError:
        return None, _json_error("desktop.invalid_request", "observation must be a valid UUID.")
    obs = last_obs.pop(obs_id, None)
    if obs is None:
        return None, _json_error(
            "desktop.stale_observation",
            "Observation token is stale or unknown. Call desktop_observe again.",
        )
    return obs, None


def _make_act(
    session: DesktopVisionSession,
    gate: object | None,
    last_obs: dict[UUID, DesktopVisionObservation],
) -> Callable[..., str]:
    def desktop_act(**kwargs: object) -> str:
        tier = _tier_blocked(gate)
        if tier is not None:
            return _json_error("permission.denied", f"Desktop tools are disabled in '{tier}' tier.")
        action = str(kwargs.get("action") or "")
        if action == "switch_window":
            return _dispatch_switch(session, kwargs)
        obs, obs_error = _resolve_observation(kwargs, last_obs)
        if obs_error is not None or obs is None:
            return obs_error or _json_error("desktop.stale_observation", "Missing observation.")
        try:
            proposal = DesktopStepProposal.model_validate(
                {
                    "action": action,
                    "x": kwargs.get("x"),
                    "y": kwargs.get("y"),
                    "to_x": kwargs.get("to_x"),
                    "to_y": kwargs.get("to_y"),
                    "delta_x": kwargs.get("delta_x") or 0,
                    "delta_y": kwargs.get("delta_y") or 0,
                    "text": kwargs.get("text"),
                    "combo": kwargs.get("combo"),
                    "candidates": 1,
                    "reason": str(kwargs.get("reason") or action),
                }
            )
            receipt = session.execute_step(
                obs,
                proposal,
                verify_visual_change=bool(kwargs.get("verify_visual_change", False)),
            )
        except DesktopVisionError as exc:
            return _json_error(exc.code, exc.detail, receipt=_latest_receipt(session))
        except ValueError as exc:
            return _json_error("desktop.invalid_proposal", str(exc))
        return _json_receipt(receipt)

    return desktop_act


def _make_stop(session: DesktopVisionSession, gate: object | None) -> Callable[..., str]:
    def desktop_stop(reason: str = "Stopped by tool call") -> str:
        tier = _tier_blocked(gate)
        if tier is not None:
            return _json_error("permission.denied", f"Desktop tools are disabled in '{tier}' tier.")
        receipt = session.stop(reason=reason)
        return _json_receipt(receipt)

    return desktop_stop


def register_desktop_tools(
    registry: ToolRegistry,
    *,
    session: DesktopVisionSession,
    gate: object | None = None,
) -> None:
    """Register opt-in macOS desktop vision tools onto *registry*."""
    last_obs: dict[UUID, DesktopVisionObservation] = {}
    registry.register(DESKTOP_LIST_WINDOWS_SCHEMA, _make_list_windows(session, gate))
    registry.register(DESKTOP_OBSERVE_SCHEMA, _make_observe(session, gate, last_obs))
    registry.register(DESKTOP_ACT_SCHEMA, _make_act(session, gate, last_obs))
    registry.register(DESKTOP_STOP_SCHEMA, _make_stop(session, gate))
