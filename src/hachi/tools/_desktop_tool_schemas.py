"""JSON schemas for opt-in LLM-callable macOS desktop vision tools."""

from __future__ import annotations

from typing import Any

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

DESKTOP_INSPECT_SCHEMA: dict[str, Any] = {
    "name": "desktop_inspect",
    "description": (
        "Capture a high-resolution native 2x Retina close-up crop of a sub-region "
        "(x, y, width, height in the current observation's picture pixels) when small text "
        "or dense buttons need sharper detail. Coordinates in the returned crop can be clicked "
        "directly with desktop_act using the returned observation UUID."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "x": {"type": "number", "description": "Left edge in current picture pixels."},
            "y": {"type": "number", "description": "Top edge in current picture pixels."},
            "width": {"type": "number", "description": "Crop width in current picture pixels."},
            "height": {"type": "number", "description": "Crop height in current picture pixels."},
            "observation": {
                "type": "string",
                "description": "Optional active observation UUID to verify against.",
            },
        },
        "required": ["x", "y", "width", "height"],
    },
}

DESKTOP_ACT_SCHEMA: dict[str, Any] = {
    "name": "desktop_act",
    "description": (
        "Perform one desktop action OR an ordered fail-fast batch (`actions`) bound to the "
        "latest observation token: click, double_click, right_click, drag, scroll, type_text, "
        "paste_text, hotkey, symbolic_hotkey, wait, switch_window, or launch_app. "
        "Prefer batching predictable UI sequences (for example clicking a search bar, pasting "
        "text, and pressing return, or clicking consecutive keypad buttons) into one call. "
        "Every side-effecting action records an ADR-0011 receipt."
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
                    "symbolic_hotkey",
                    "wait",
                    "switch_window",
                    "launch_app",
                ],
                "description": "Single desktop action to perform (omit when passing `actions`).",
            },
            "actions": {
                "type": "array",
                "description": (
                    "Ordered list of up to 12 desktop actions executed fail-fast in one turn "
                    "(each object has `action` plus its coordinates/text/combo/name/timeout_ms)."
                ),
                "items": {"type": "object"},
            },
            "observation": {
                "type": "string",
                "description": (
                    "One-use observation UUID from desktop_observe or desktop_inspect "
                    "(omitted for switch_window, launch_app, and standalone wait)."
                ),
            },
            "x": {"type": "number", "description": "Picture-pixel X coordinate."},
            "y": {"type": "number", "description": "Picture-pixel Y coordinate."},
            "to_x": {"type": "number", "description": "Drag destination pixel X."},
            "to_y": {"type": "number", "description": "Drag destination pixel Y."},
            "delta_x": {
                "type": "integer",
                "description": "Horizontal scroll pixels (negative = right, positive = left).",
            },
            "delta_y": {
                "type": "integer",
                "description": "Vertical scroll pixels (negative = down, positive = up).",
            },
            "text": {"type": "string", "description": "Text for type_text or paste_text."},
            "combo": {"type": "string", "description": "Hotkey chord such as 'cmd+s' or 'return'."},
            "name": {
                "type": "string",
                "enum": [
                    "spotlight",
                    "mission_control",
                    "app_windows",
                    "space_left",
                    "space_right",
                    "app_switcher",
                ],
                "description": "Semantic macOS shortcut name for symbolic_hotkey.",
            },
            "app": {
                "type": "string",
                "description": "Application name or bundle ID for launch_app (e.g. 'Calculator').",
            },
            "pid": {"type": "integer", "description": "Target app PID for switch_window."},
            "window_id": {"type": "integer", "description": "Target window id for switch_window."},
            "timeout_ms": {
                "type": "integer",
                "description": "Wait duration in milliseconds for `wait` (50 to 5000).",
            },
            "verify_visual_change": {
                "type": "boolean",
                "description": "Whether click must observe a visual repaint (default false).",
            },
            "auto_observe": {
                "type": "boolean",
                "description": "Capture and return one fresh settled screenshot after acting.",
            },
            "confirmed": {
                "type": "boolean",
                "description": (
                    "Set true only after explicit user confirmation for high-risk actions "
                    "(delete, send, purchase)."
                ),
            },
            "reason": {
                "type": "string",
                "description": "Short explanation recorded in the receipt.",
            },
        },
        "required": [],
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
