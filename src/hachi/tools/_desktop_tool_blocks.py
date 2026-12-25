"""Multimodal ToolResultBlocks builders and batch parsing for desktop tools."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from hachi.core.agent import ToolResultBlocks
from hachi.core.devices import (
    DesktopActionReceipt,
    DesktopBatchResult,
    DesktopBatchStep,
    DesktopVisionError,
    DesktopVisionObservation,
)

if TYPE_CHECKING:
    from uuid import UUID

_BATCH_ACTION_NAMES = frozenset(
    {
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
    }
)


def observation_meta(obs: DesktopVisionObservation, *, scope: str) -> dict[str, object]:
    """Build compact JSON metadata for one captured desktop observation."""
    return {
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
    }


def receipt_meta(receipt: DesktopActionReceipt) -> dict[str, object]:
    """Build compact JSON metadata for one ADR-0011 desktop receipt."""
    return {
        "receipt_id": receipt.receipt_id,
        "operation": receipt.operation,
        "effect_status": receipt.effect_status,
        "verification_status": receipt.verification.status,
        "dispatch_ms": round(receipt.dispatch_ms, 2),
    }


def build_image_tool_result(
    payload: dict[str, object],
    obs: DesktopVisionObservation,
    *,
    inline_images: bool,
    summary: str,
) -> ToolResultBlocks | str:
    """Return canonical ``ToolResultBlocks`` (text + base64 image) or plain JSON."""
    text_json = json.dumps(payload, separators=(",", ":"))
    if not inline_images:
        return text_json

    media_type = "image/png" if obs.image_format == "png" else "image/jpeg"
    raw_bytes = Path(obs.image_path).read_bytes()
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    hint = (
        f"Attached desktop frame ({obs.image_width}x{obs.image_height} px, "
        f"origin (0,0) top-left, observation={obs.observation})."
    )
    return ToolResultBlocks(
        blocks=[
            {"type": "text", "text": f"{text_json}\n{hint}"},
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type,
                    "data": b64,
                },
            },
        ],
        summary=summary,
    )


def parse_batch_steps(raw_actions: object) -> tuple[DesktopBatchStep, ...]:
    """Validate an LLM-provided ``actions`` array into frozen ``DesktopBatchStep`` items."""
    if not isinstance(raw_actions, list) or not raw_actions:
        raise DesktopVisionError(
            "actions must be a non-empty list of desktop step objects.",
            code="desktop.invalid_request",
        )
    parsed: list[DesktopBatchStep] = []
    for item in raw_actions:
        if not isinstance(item, dict):
            raise DesktopVisionError(
                "Each entry in actions must be an object.",
                code="desktop.invalid_request",
            )
        act = str(item.get("action") or "")
        if act not in _BATCH_ACTION_NAMES:
            raise DesktopVisionError(
                f"Unsupported batch action '{act}'.",
                code="desktop.invalid_request",
            )
        parsed.append(_step_from_dict(act, item))
    return tuple(parsed)


def _opt_float(val: object) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int | float):
        return float(val)
    return None


def _opt_int(val: object, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, int):
        return val
    return default


def _opt_str(val: object) -> str | None:
    return val if isinstance(val, str) else None


def _step_from_dict(act: str, item: dict[str, Any]) -> DesktopBatchStep:
    action_lit: Literal[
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
    ] = act  # type: ignore[assignment]
    return DesktopBatchStep(
        action=action_lit,
        x=_opt_float(item.get("x")),
        y=_opt_float(item.get("y")),
        to_x=_opt_float(item.get("to_x")),
        to_y=_opt_float(item.get("to_y")),
        delta_x=_opt_int(item.get("delta_x"), 0),
        delta_y=_opt_int(item.get("delta_y"), 0),
        text=_opt_str(item.get("text")),
        combo=_opt_str(item.get("combo")),
        name=_opt_str(item.get("name")),
        timeout_ms=_opt_int(item.get("timeout_ms"), 350),
        verify_visual_change=bool(item.get("verify_visual_change", False)),
        reason=str(item.get("reason") or act),
    )


def format_batch_result(
    result: DesktopBatchResult,
    *,
    last_obs: dict[UUID, DesktopVisionObservation],
    inline_images: bool,
) -> ToolResultBlocks | str:
    """Format a ``DesktopBatchResult`` and attach its settled frame if present."""
    payload: dict[str, object] = {
        "ok": result.error_code is None,
        "completed": len(result.receipts),
        "receipts": [receipt_meta(r) for r in result.receipts],
    }
    if result.error_code is not None:
        payload["code"] = result.error_code
        payload["error"] = result.error_message or result.error_code
        payload["stopped_index"] = result.stopped_index

    obs = result.observation
    if obs is not None:
        last_obs.clear()
        last_obs[obs.observation] = obs
        payload["observation"] = str(obs.observation)
        payload["image_width"] = obs.image_width
        payload["image_height"] = obs.image_height
        payload["image_path"] = obs.image_path
        return build_image_tool_result(
            payload,
            obs,
            inline_images=inline_images,
            summary=(
                f"Executed {len(result.receipts)} desktop action(s) and captured "
                f"{obs.image_width}x{obs.image_height} frame"
            ),
        )
    return json.dumps(payload, separators=(",", ":"))
