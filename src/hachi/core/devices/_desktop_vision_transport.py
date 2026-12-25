"""Synchronous JSONL subprocess pipe transport for the local macOS vision helper."""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from hachi.core.devices._desktop_vision_protocol import (
    DesktopActionResult,
    DesktopClickRequest,
    DesktopDisplaySummary,
    DesktopInspectRegionRequest,
    DesktopObserveRequest,
    DesktopVisionError,
    DesktopVisionObservation,
    DesktopVisionStatus,
    DesktopWaitResult,
    DesktopWindowSummary,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

_MAX_FRAME_BYTES = 65536
_MAX_TEXT_BYTES = 512
_MAX_PASTE_TEXT_BYTES = 16384


class _WireFrame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    v: Annotated[int, Field(ge=1, le=1)] = 1


class _WindowListReply(_WireFrame):
    windows: tuple[DesktopWindowSummary, ...]


class _DisplayListReply(_WireFrame):
    displays: tuple[DesktopDisplaySummary, ...]


class _LaunchAppReply(_WireFrame):
    window: DesktopWindowSummary


class _RefusedReply(_WireFrame):
    error: Literal[
        "screen_recording_denied",
        "post_event_denied",
        "secure_input_active",
        "user_interrupted",
        "wrong_window",
        "stale_observation",
        "target_moved",
        "target_occluded",
        "ambiguous_target",
        "out_of_bounds",
        "unverified",
        "native_error",
        "invalid_request",
    ]


_WIRE_REPLY: TypeAdapter[
    DesktopVisionStatus
    | DesktopVisionObservation
    | DesktopActionResult
    | DesktopWaitResult
    | _WindowListReply
    | _DisplayListReply
    | _LaunchAppReply
    | _RefusedReply
] = TypeAdapter(
    DesktopVisionStatus
    | DesktopVisionObservation
    | DesktopActionResult
    | DesktopWaitResult
    | _WindowListReply
    | _DisplayListReply
    | _LaunchAppReply
    | _RefusedReply
)


def _validate_text_bytes(text: str, *, max_bytes: int = _MAX_TEXT_BYTES) -> None:
    size = len(text.encode("utf-8"))
    if not 1 <= size <= max_bytes:
        raise DesktopVisionError(
            f"Text length must be between 1 and {max_bytes} UTF-8 bytes.",
            code="desktop.invalid_request",
        )


def _read_jsonl_frame(fd: int, deadline: float) -> bytes:
    data = bytearray()
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            raise DesktopVisionError(
                "Desktop helper timed out. Inspect the target window before retrying.",
                code="desktop.timeout",
            )
        chunk = os.read(fd, _MAX_FRAME_BYTES + 1 - len(data))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) >= _MAX_FRAME_BYTES or b"\n" in chunk:
            break
    if len(data) > _MAX_FRAME_BYTES or not data.endswith(b"\n") or data.count(b"\n") != 1:
        raise DesktopVisionError(
            "Desktop helper returned an invalid frame. Start a new session.",
            code="desktop.invalid_frame",
        )
    return bytes(data[:-1])


class DesktopVisionPipeTransport:
    """Synchronous JSONL pipe transport owning one local macOS helper process."""

    def __init__(self, command: Sequence[str], *, timeout: float = 15.0) -> None:
        if sys.platform not in {"darwin", "linux"}:
            raise DesktopVisionError(
                "Desktop helper pipes require macOS or Linux.",
                code="desktop.unsupported_platform",
            )
        if not command or not Path(command[0]).is_absolute():
            raise DesktopVisionError(
                "Use an absolute path to the local desktop helper binary.",
                code="desktop.invalid_helper_path",
            )
        try:
            self._process = subprocess.Popen(  # noqa: S603 - Caller supplies local helper binary.
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise DesktopVisionError(
                "Could not start the local desktop vision helper.",
                code="desktop.helper_launch_failed",
            ) from exc
        self._timeout = timeout
        self._closed = False
        self._io_lock = threading.RLock()

    def status(self) -> DesktopVisionStatus:
        """Return permission and target-window status."""
        reply = self._exchange({"v": 1, "op": "status"})
        if not isinstance(reply, DesktopVisionStatus):
            raise self._invalid_reply()
        return reply

    def list_windows(
        self,
        *,
        owner_contains: str | None = None,
    ) -> tuple[DesktopWindowSummary, ...]:
        """List visible layer-0 application windows."""
        req: dict[str, object] = {"v": 1, "op": "list_windows"}
        if owner_contains:
            req["owner_contains"] = owner_contains
        reply = self._exchange(req)
        if not isinstance(reply, _WindowListReply):
            raise self._invalid_reply()
        return reply.windows

    def list_displays(self) -> tuple[DesktopDisplaySummary, ...]:
        """List active macOS displays with desktop bounds and Retina scale."""
        reply = self._exchange({"v": 1, "op": "list_displays"})
        if not isinstance(reply, _DisplayListReply):
            raise self._invalid_reply()
        return reply.displays

    def switch_window(self, *, pid: int, window_id: int) -> DesktopActionResult:
        """Activate and attach the helper to another window."""
        return self._expect_action(
            {"v": 1, "op": "switch_window", "pid": pid, "window_id": window_id}
        )

    def observe(
        self,
        request: DesktopObserveRequest | None = None,
    ) -> DesktopVisionObservation:
        """Capture one frame of the active window."""
        return self._send_observe("observe", request or DesktopObserveRequest())

    def observe_display(
        self,
        request: DesktopObserveRequest | None = None,
    ) -> DesktopVisionObservation:
        """Capture one full-display frame including Menu Bar and Dock."""
        return self._send_observe("observe_display", request or DesktopObserveRequest())

    def rearm(
        self,
        *,
        scope: Literal["window", "display"] = "window",
        display_id: int | None = None,
        capture_scale: float | None = None,
        max_dimension: int | None = None,
    ) -> DesktopVisionObservation:
        """Re-arm a fresh one-use token from the warm stream without JPEG encoding."""
        req: dict[str, object] = {"v": 1, "op": "rearm", "scope": scope}
        if display_id is not None:
            req["display_id"] = display_id
        if capture_scale is not None:
            req["capture_scale"] = capture_scale
        if max_dimension is not None:
            req["max_dimension"] = max_dimension
        reply = self._exchange(req)
        if not isinstance(reply, DesktopVisionObservation):
            raise self._invalid_reply()
        return reply

    def click(self, request: DesktopClickRequest) -> DesktopActionResult:
        """Dispatch a Quartz click bound to one observation."""
        return self._obs_action(
            "click",
            request.observation,
            x=request.x,
            y=request.y,
            button=request.button,
            candidates=request.candidates,
            verify_visual_change=request.verify_visual_change,
        )

    def drag(
        self, *, observation: UUID, x: float, y: float, to_x: float, to_y: float
    ) -> DesktopActionResult:
        """Dispatch an interpolated Quartz drag bound to one observation."""
        return self._obs_action("drag", observation, x=x, y=y, to_x=to_x, to_y=to_y)

    def scroll(
        self, *, observation: UUID, x: float, y: float, delta_x: int = 0, delta_y: int = 0
    ) -> DesktopActionResult:
        """Dispatch a Quartz scroll bound to one observation."""
        return self._obs_action("scroll", observation, x=x, y=y, delta_x=delta_x, delta_y=delta_y)

    def type_text(self, *, observation: UUID, text: str) -> DesktopActionResult:
        """Dispatch Unicode keyboard events."""
        _validate_text_bytes(text)
        return self._obs_action("type_text", observation, text=text)

    def paste_text(self, *, observation: UUID, text: str) -> DesktopActionResult:
        """Dispatch clipboard-preserving paste text."""
        _validate_text_bytes(text, max_bytes=_MAX_PASTE_TEXT_BYTES)
        return self._obs_action("paste_text", observation, text=text)

    def hotkey(self, *, observation: UUID, combo: str) -> DesktopActionResult:
        """Dispatch a keyboard hotkey chord."""
        return self._obs_action("hotkey", observation, combo=combo)

    def launch_app(self, *, app: str) -> DesktopWindowSummary:
        """Launch or activate a macOS application and switch target to its window."""
        reply = self._exchange({"v": 1, "op": "launch_app", "app": app})
        if not isinstance(reply, _LaunchAppReply):
            raise self._invalid_reply()
        return reply.window

    def inspect_region(
        self,
        request: DesktopInspectRegionRequest,
    ) -> DesktopVisionObservation:
        """Capture a high-resolution Retina crop of the active observation."""
        req: dict[str, object] = {
            "v": 1,
            "op": "inspect_region",
            "x": request.x,
            "y": request.y,
            "width": request.width,
            "height": request.height,
            "image_format": request.image_format,
            "jpeg_quality": request.jpeg_quality,
        }
        if request.observation is not None:
            req["observation"] = str(request.observation)
        reply = self._exchange(req)
        if not isinstance(reply, DesktopVisionObservation):
            raise self._invalid_reply()
        return reply

    def wait(self, *, timeout_ms: int = 500) -> DesktopWaitResult:
        """Wait for a warm-stream repaint or until timeout."""
        reply = self._exchange({"v": 1, "op": "wait", "timeout_ms": timeout_ms})
        if not isinstance(reply, DesktopWaitResult):
            raise self._invalid_reply()
        return reply

    def symbolic_hotkey(self, *, observation: UUID, name: str) -> DesktopActionResult:
        """Dispatch a semantic macOS navigation shortcut mapped locally."""
        return self._obs_action("symbolic_hotkey", observation, name=name)

    def set_overlay_state(
        self,
        *,
        state: Literal["idle", "heard", "thinking", "acting", "speaking", "stopped"],
        caption: str | None = None,
        mic_level: float | None = None,
    ) -> DesktopActionResult:
        """Update the optional Aurora orb HUD state over the pipe."""
        req: dict[str, object] = {"v": 1, "op": "set_overlay_state", "state": state}
        if caption is not None:
            req["caption"] = caption
        if mic_level is not None:
            req["mic_level"] = mic_level
        return self._expect_action(req)

    def release(self) -> DesktopActionResult:
        """Release all held mouse buttons and modifier keys."""
        return self._expect_action({"v": 1, "op": "release"})

    def close(self) -> None:
        """Close pipes and reap the local helper subprocess."""
        with self._io_lock:
            if self._closed:
                return
            self._closed = True
            for handle in (self._process.stdin, self._process.stdout):
                if handle is not None:
                    handle.close()
            try:
                self._process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()

    def _send_observe(
        self,
        op: Literal["observe", "observe_display"],
        opts: DesktopObserveRequest,
    ) -> DesktopVisionObservation:
        req: dict[str, object] = {
            "v": 1,
            "op": op,
            "mode": opts.mode,
            "image_format": opts.image_format,
            "jpeg_quality": opts.jpeg_quality,
        }
        if opts.capture_scale is not None:
            req["capture_scale"] = opts.capture_scale
        if opts.max_dimension is not None:
            req["max_dimension"] = opts.max_dimension
        if opts.display_id is not None:
            req["display_id"] = opts.display_id
        reply = self._exchange(req)
        if not isinstance(reply, DesktopVisionObservation):
            raise self._invalid_reply()
        return reply

    def _obs_action(self, op: str, observation: UUID, **fields: object) -> DesktopActionResult:
        return self._expect_action({"v": 1, "op": op, "observation": str(observation), **fields})

    def _expect_action(self, request: dict[str, object]) -> DesktopActionResult:
        reply = self._exchange(request)
        if not isinstance(reply, DesktopActionResult) or not reply.verified:
            raise self._invalid_reply()
        return reply

    def _invalid_reply(self) -> DesktopVisionError:
        self.close()
        return DesktopVisionError(
            "Desktop helper returned an unexpected reply. Start a new session.",
            code="desktop.invalid_reply",
        )

    def _exchange(
        self,
        request: dict[str, object],
    ) -> (
        DesktopVisionStatus
        | DesktopVisionObservation
        | DesktopActionResult
        | DesktopWaitResult
        | _WindowListReply
        | _DisplayListReply
        | _LaunchAppReply
    ):
        payload = json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(payload) > _MAX_FRAME_BYTES:
            raise DesktopVisionError(
                f"Desktop helper request exceeds the {_MAX_FRAME_BYTES // 1024} KiB frame limit.",
                code="desktop.frame_too_large",
            )
        with self._io_lock:
            if self._closed:
                raise DesktopVisionError(
                    "The desktop vision session is closed. Start a new session.",
                    code="desktop.session_closed",
                )
            stdin, stdout = self._process.stdin, self._process.stdout
            if stdin is None or stdout is None:
                raise self._invalid_reply()
            deadline = time.monotonic() + self._timeout
            try:
                stdin.write(payload)
                stdin.flush()
                raw = _read_jsonl_frame(stdout.fileno(), deadline)
                reply = _WIRE_REPLY.validate_json(raw)
            except (ValidationError, OSError) as exc:
                raise self._invalid_reply() from exc
            except DesktopVisionError:
                self.close()
                raise
        if isinstance(reply, _RefusedReply):
            raise DesktopVisionError(
                f"Desktop helper refused the operation: {reply.error}.",
                code=f"desktop.{reply.error}",
            )
        return reply
