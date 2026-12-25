"""Wire models, coordinate transforms, and JSONL pipe transport for macOS vision."""

from __future__ import annotations

import json
import math
import os
import select
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Protocol
from uuid import UUID

if TYPE_CHECKING:
    from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter, ValidationError

from hachi.core.errors import DesktopError

_MAX_FRAME_BYTES = 16384
_MAX_TEXT_BYTES = 512


class DesktopVisionError(DesktopError):
    """Raised when the macOS vision helper, transport, or policy rejects an action."""


class DesktopWindowFrame(BaseModel):
    """Top-left CoreGraphics desktop bounds of a window in points."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    x: float
    y: float
    width: Annotated[float, Field(gt=0)]
    height: Annotated[float, Field(gt=0)]


class _WireFrame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    v: Annotated[int, Field(ge=1, le=1)] = 1


class DesktopVisionStatus(_WireFrame):
    """Permission, display-scale, and target-window status from the helper."""

    screen_recording: StrictBool
    post_event: StrictBool
    accessibility: StrictBool
    window_id: int
    backing_scale: float
    canvas_ax_actionable_count: int


class DesktopWindowSummary(BaseModel):
    """Visible macOS layer-0 application window reported by the helper."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    pid: int
    window_id: int
    owner: str
    title: str
    bounds: DesktopWindowFrame


class _WindowListReply(_WireFrame):
    windows: tuple[DesktopWindowSummary, ...]


class DesktopVisionObservation(_WireFrame):
    """One-use visual observation token paired with its picture-to-desktop transform."""

    observation: UUID
    frame_generation: int
    mode: Literal["on_demand", "warm_stream"]
    image_format: Literal["png", "jpeg"] = "png"
    image_path: str
    image_width: Annotated[int, Field(gt=0)]
    image_height: Annotated[int, Field(gt=0)]
    image_bytes: int = 0
    window_frame: DesktopWindowFrame
    backing_scale: Annotated[float, Field(gt=0)]
    capture_scale: Annotated[float, Field(gt=0)]
    capture_ms: float
    encode_ms: float


class DesktopActionResult(_WireFrame):
    """Verified action acknowledgement returned by the local helper."""

    verified: StrictBool
    dispatch_verify_ms: float


@dataclass(frozen=True, slots=True)
class DesktopClickRequest:
    """Validated parameters for a Quartz click bound to one observation."""

    observation: UUID
    x: float
    y: float
    button: Literal["left", "right", "double"] = "left"
    candidates: int = 1
    verify_visual_change: bool = True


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


class DesktopStepProposal(BaseModel):
    """Validated vision-model proposal for one desktop action step."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    action: Literal[
        "click",
        "double_click",
        "right_click",
        "drag",
        "scroll",
        "type_text",
        "paste_text",
        "hotkey",
        "done",
        "refuse",
    ]
    x: float | None = None
    y: float | None = None
    to_x: float | None = None
    to_y: float | None = None
    delta_x: int = 0
    delta_y: int = 0
    text: Annotated[str | None, Field(max_length=_MAX_TEXT_BYTES)] = None
    combo: Annotated[str | None, Field(max_length=64)] = None
    candidates: Annotated[int, Field(ge=0)] = 1
    answer: Annotated[str, Field(max_length=256)] = ""
    reason: Annotated[str, Field(max_length=256)] = ""


_WIRE_REPLY: TypeAdapter[
    DesktopVisionStatus
    | DesktopVisionObservation
    | DesktopActionResult
    | _WindowListReply
    | _RefusedReply
] = TypeAdapter(
    DesktopVisionStatus
    | DesktopVisionObservation
    | DesktopActionResult
    | _WindowListReply
    | _RefusedReply
)


def picture_pixel_to_desktop_point(
    *,
    pixel_x: float,
    pixel_y: float,
    image_width: int,
    image_height: int,
    window_frame: DesktopWindowFrame,
) -> tuple[float, float]:
    """Map picture-pixel coordinates to Quartz top-left desktop points."""
    if image_width <= 0 or image_height <= 0:
        raise DesktopVisionError(
            "Captured image dimensions must be positive.",
            code="desktop.invalid_image",
        )
    if not (math.isfinite(pixel_x) and math.isfinite(pixel_y)):
        raise DesktopVisionError(
            "Proposed coordinates must be finite numbers.",
            code="desktop.out_of_bounds",
        )
    if pixel_x < 0.0 or pixel_y < 0.0 or pixel_x >= image_width or pixel_y >= image_height:
        raise DesktopVisionError(
            "Proposed coordinates fall outside the captured image.",
            code="desktop.out_of_bounds",
        )
    desktop_x = window_frame.x + (pixel_x / image_width) * window_frame.width
    desktop_y = window_frame.y + (pixel_y / image_height) * window_frame.height
    return (desktop_x, desktop_y)


def _extract_json_object(raw_text: str) -> str:
    stripped = raw_text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            stripped = "\n".join(lines[1:-1]).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise DesktopVisionError(
            "Model reply did not contain a JSON proposal object.",
            code="desktop.invalid_proposal",
        )
    return stripped[start : end + 1]


def _validate_bounds(
    x: float | None,
    y: float | None,
    *,
    image_width: int,
    image_height: int,
) -> None:
    if x is None or y is None:
        raise DesktopVisionError(
            "Coordinate proposal omitted x or y.",
            code="desktop.invalid_proposal",
        )
    if not (math.isfinite(x) and math.isfinite(y)):
        raise DesktopVisionError(
            "Proposed coordinates must be finite numbers.",
            code="desktop.out_of_bounds",
        )
    if not (0.0 <= x < image_width and 0.0 <= y < image_height):
        raise DesktopVisionError(
            "Proposed coordinates fall outside the captured frame.",
            code="desktop.out_of_bounds",
        )


def parse_desktop_step_proposal(
    raw_text: str,
    *,
    image_width: int,
    image_height: int,
) -> DesktopStepProposal:
    """Parse and validate a model JSON desktop proposal against frame bounds."""
    snippet = _extract_json_object(raw_text)
    try:
        proposal = DesktopStepProposal.model_validate_json(snippet)
    except ValidationError as exc:
        raise DesktopVisionError(
            "Model reply did not match the desktop step proposal schema.",
            code="desktop.invalid_proposal",
        ) from exc

    if proposal.action in {"done", "refuse"}:
        return proposal
    if proposal.action in {"click", "double_click", "right_click", "scroll"}:
        if proposal.candidates != 1:
            return DesktopStepProposal(
                action="refuse",
                candidates=proposal.candidates,
                reason=proposal.reason or "Target is ambiguous or missing.",
            )
        _validate_bounds(proposal.x, proposal.y, image_width=image_width, image_height=image_height)
        return proposal
    if proposal.action == "drag":
        _validate_bounds(proposal.x, proposal.y, image_width=image_width, image_height=image_height)
        _validate_bounds(
            proposal.to_x,
            proposal.to_y,
            image_width=image_width,
            image_height=image_height,
        )
        return proposal
    if proposal.action in {"type_text", "paste_text"} and not proposal.text:
        raise DesktopVisionError(
            f"Proposal action {proposal.action} requires non-empty text.",
            code="desktop.invalid_proposal",
        )
    if proposal.action == "hotkey" and not proposal.combo:
        raise DesktopVisionError(
            "Proposal action hotkey requires a non-empty key combo.",
            code="desktop.invalid_proposal",
        )
    return proposal


class DesktopVisionTransport(Protocol):
    """Low-level synchronous transport to a local desktop vision helper."""

    def status(self) -> DesktopVisionStatus:
        """Query permission, display scale, and active target window status."""

    def list_windows(
        self,
        *,
        owner_contains: str | None = None,
    ) -> tuple[DesktopWindowSummary, ...]:
        """List visible layer-0 application windows."""

    def switch_window(self, *, pid: int, window_id: int) -> DesktopActionResult:
        """Activate and bind the helper to another window."""

    def observe(
        self,
        *,
        mode: Literal["on_demand", "warm_stream"] = "warm_stream",
        capture_scale: float | None = None,
        image_format: Literal["png", "jpeg"] = "jpeg",
        jpeg_quality: float = 0.80,
        max_dimension: int | None = 1280,
    ) -> DesktopVisionObservation:
        """Capture one frame and return its one-use observation token."""

    def click(self, request: DesktopClickRequest) -> DesktopActionResult:
        """Dispatch a verified Quartz mouse click."""

    def drag(
        self,
        *,
        observation: UUID,
        x: float,
        y: float,
        to_x: float,
        to_y: float,
    ) -> DesktopActionResult:
        """Dispatch an interpolated Quartz drag."""

    def scroll(
        self,
        *,
        observation: UUID,
        x: float,
        y: float,
        delta_x: int = 0,
        delta_y: int = 0,
    ) -> DesktopActionResult:
        """Dispatch a Quartz pixel scroll."""

    def type_text(self, *, observation: UUID, text: str) -> DesktopActionResult:
        """Dispatch Unicode keyboard events."""

    def paste_text(self, *, observation: UUID, text: str) -> DesktopActionResult:
        """Dispatch clipboard-preserving paste text."""

    def hotkey(self, *, observation: UUID, combo: str) -> DesktopActionResult:
        """Dispatch a keyboard hotkey chord."""

    def release(self) -> DesktopActionResult:
        """Release all held mouse buttons and modifier keys."""

    def close(self) -> None:
        """Close the transport and clean up its local resources."""


def _validate_text_bytes(text: str) -> None:
    size = len(text.encode("utf-8"))
    if not 1 <= size <= _MAX_TEXT_BYTES:
        raise DesktopVisionError(
            f"Text length must be between 1 and {_MAX_TEXT_BYTES} UTF-8 bytes.",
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

    def switch_window(self, *, pid: int, window_id: int) -> DesktopActionResult:
        """Activate and attach the helper to another window."""
        return self._expect_action(
            {"v": 1, "op": "switch_window", "pid": pid, "window_id": window_id}
        )

    def observe(
        self,
        *,
        mode: Literal["on_demand", "warm_stream"] = "warm_stream",
        capture_scale: float | None = None,
        image_format: Literal["png", "jpeg"] = "jpeg",
        jpeg_quality: float = 0.80,
        max_dimension: int | None = 1280,
    ) -> DesktopVisionObservation:
        """Capture one frame and return its one-use observation token."""
        req: dict[str, object] = {
            "v": 1,
            "op": "observe",
            "mode": mode,
            "image_format": image_format,
            "jpeg_quality": jpeg_quality,
        }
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
        _validate_text_bytes(text)
        return self._obs_action("paste_text", observation, text=text)

    def hotkey(self, *, observation: UUID, combo: str) -> DesktopActionResult:
        """Dispatch a keyboard hotkey chord."""
        return self._obs_action("hotkey", observation, combo=combo)

    def release(self) -> DesktopActionResult:
        """Release all held mouse buttons and modifier keys."""
        return self._expect_action({"v": 1, "op": "release"})

    def close(self) -> None:
        """Close pipes and reap the local helper subprocess."""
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
    ) -> DesktopVisionStatus | DesktopVisionObservation | DesktopActionResult | _WindowListReply:
        if self._closed:
            raise DesktopVisionError(
                "The desktop vision session is closed. Start a new session.",
                code="desktop.session_closed",
            )
        payload = json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(payload) > _MAX_FRAME_BYTES:
            raise DesktopVisionError(
                "Desktop helper request exceeds the 16 KiB frame limit.",
                code="desktop.frame_too_large",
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
