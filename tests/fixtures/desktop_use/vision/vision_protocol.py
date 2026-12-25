"""Typed protocol and coordinate helpers for the macOS vision desktop fixture."""

from __future__ import annotations

import json
import math
import os
import select
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter, ValidationError

_MAX_FRAME_BYTES = 16384


class VisionProtocolError(RuntimeError):
    """Raised when the vision helper or model proposal violates the contract."""

    def __init__(self, message: str, *, code: str = "vision.protocol_error") -> None:
        super().__init__(message)
        self.code = code


class WindowFrame(BaseModel):
    """Top-left CoreGraphics desktop bounds of the target window in points."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    x: float
    y: float
    width: Annotated[float, Field(gt=0)]
    height: Annotated[float, Field(gt=0)]


class _Frame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    v: Annotated[int, Field(ge=1, le=1)] = 1


class VisionStatus(_Frame):
    """Permission and window status reported by the native vision peer."""

    screen_recording: StrictBool
    post_event: StrictBool
    accessibility: StrictBool
    window_id: int
    backing_scale: float
    canvas_ax_actionable_count: int


class VisionObservation(_Frame):
    """One-use visual observation token paired with its picture-to-desktop transform."""

    observation: UUID
    frame_generation: int
    mode: Literal["on_demand", "warm_stream"]
    image_format: Literal["png", "jpeg"] = "png"
    image_path: str
    image_width: Annotated[int, Field(gt=0)]
    image_height: Annotated[int, Field(gt=0)]
    image_bytes: int = 0
    window_frame: WindowFrame
    backing_scale: Annotated[float, Field(gt=0)]
    capture_scale: Annotated[float, Field(gt=0)]
    capture_ms: float
    encode_ms: float


class VisionClickResult(_Frame):
    """Verified click reply from the native vision peer."""

    verified: StrictBool
    dispatch_verify_ms: float


class CapturePathStats(BaseModel):
    """Latency percentiles for one ScreenCaptureKit capture mode."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    mode: Literal["on_demand", "warm_stream"]
    samples: int
    p50_ms: float
    p95_ms: float
    mean_ms: float
    encode_p50_ms: float
    encode_p95_ms: float


class CaptureBenchmarkReport(BaseModel):
    """Comparison between on-demand capture and a warm latest-frame stream."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    backing_scale: float
    capture_scale: float
    image_width: int
    image_height: int
    on_demand: CapturePathStats
    warm_stream: CapturePathStats


class _BenchmarkReply(_Frame):
    benchmark: CaptureBenchmarkReport


class CanvasRect(BaseModel):
    """Fixture-internal canvas button bounds for independent verification."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    x: float
    y: float
    width: float
    height: float


class CanvasFixtureState(BaseModel):
    """Independent ground-truth state written by the canvas fixture process."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    arm_presses: int
    decoy_presses: int
    generation: int
    moved: StrictBool
    ambiguous: StrictBool
    occluded: StrictBool
    window_id: int
    backing_scale: float
    content_origin_y_from_top: float
    arm_rect: CanvasRect
    decoy_rect: CanvasRect


class WindowSummary(BaseModel):
    """Visible macOS layer-0 application window discovered by the native peer."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    pid: int
    window_id: int
    owner: str
    title: str
    bounds: WindowFrame


class WindowListReply(_Frame):
    """List of visible macOS windows returned by list_windows."""

    windows: tuple[WindowSummary, ...]


class FixtureReadback(_Frame):
    """Independent press counter and AX node count readback from the peer."""

    state: CanvasFixtureState
    canvas_ax_actionable_count: int


class _RefusedReply(_Frame):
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


class VisionClickProposal(BaseModel):
    """Typed click or refusal proposal returned by a vision model."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    action: Literal["click", "refuse"]
    x: float | None = None
    y: float | None = None
    candidates: Annotated[int, Field(ge=0)] = 0
    reason: Annotated[str, Field(max_length=256)] = ""


class VisionStepProposal(BaseModel):
    """Typed multi-step vision action proposal for general macOS apps."""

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
    text: Annotated[str | None, Field(max_length=512)] = None
    combo: Annotated[str | None, Field(max_length=64)] = None
    candidates: Annotated[int, Field(ge=0)] = 1
    answer: Annotated[str, Field(max_length=256)] = ""
    reason: Annotated[str, Field(max_length=256)] = ""


_REPLY_ADAPTER: TypeAdapter[
    VisionStatus
    | VisionObservation
    | VisionClickResult
    | _BenchmarkReply
    | WindowListReply
    | FixtureReadback
    | _RefusedReply
] = TypeAdapter(
    VisionStatus
    | VisionObservation
    | VisionClickResult
    | _BenchmarkReply
    | WindowListReply
    | FixtureReadback
    | _RefusedReply
)


def picture_pixel_to_desktop_point(
    *,
    pixel_x: float,
    pixel_y: float,
    image_width: int,
    image_height: int,
    window_frame: WindowFrame,
) -> tuple[float, float]:
    """Convert picture-pixel coordinates into Quartz top-left desktop points."""
    if image_width <= 0 or image_height <= 0:
        raise VisionProtocolError("Image dimensions must be positive.", code="vision.invalid_image")
    if not (math.isfinite(pixel_x) and math.isfinite(pixel_y)):
        raise VisionProtocolError(
            "Coordinates must be finite numbers.",
            code="vision.out_of_bounds",
        )
    if pixel_x < 0 or pixel_y < 0 or pixel_x >= image_width or pixel_y >= image_height:
        raise VisionProtocolError(
            "Proposed pixel coordinates lie outside the captured frame.",
            code="vision.out_of_bounds",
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
        raise VisionProtocolError(
            "Vision model reply did not contain a JSON object.",
            code="vision.invalid_proposal",
        )
    return stripped[start : end + 1]


def parse_model_proposal(
    raw_text: str,
    *,
    image_width: int,
    image_height: int,
) -> VisionClickProposal:
    """Parse and validate a model's JSON click proposal against frame bounds."""
    snippet = _extract_json_object(raw_text)
    try:
        proposal = VisionClickProposal.model_validate_json(snippet)
    except ValidationError as exc:
        raise VisionProtocolError(
            "Vision model reply did not match the click proposal schema.",
            code="vision.invalid_proposal",
        ) from exc

    if proposal.action == "refuse":
        return proposal
    if proposal.candidates != 1:
        return VisionClickProposal(
            action="refuse",
            x=None,
            y=None,
            candidates=proposal.candidates,
            reason=proposal.reason or "Target is ambiguous or missing.",
        )
    if proposal.x is None or proposal.y is None:
        raise VisionProtocolError(
            "Click proposal omitted x or y coordinates.",
            code="vision.invalid_proposal",
        )
    if not (math.isfinite(proposal.x) and math.isfinite(proposal.y)):
        raise VisionProtocolError("Click coordinates must be finite.", code="vision.out_of_bounds")
    if not (0.0 <= proposal.x < image_width and 0.0 <= proposal.y < image_height):
        raise VisionProtocolError(
            "Click coordinates fall outside the captured image bounds.",
            code="vision.out_of_bounds",
        )
    return proposal


def _validate_in_bounds(
    x: float | None,
    y: float | None,
    *,
    image_width: int,
    image_height: int,
) -> None:
    if x is None or y is None:
        raise VisionProtocolError(
            "Coordinate action omitted x or y.",
            code="vision.invalid_proposal",
        )
    if not (math.isfinite(x) and math.isfinite(y)):
        raise VisionProtocolError("Coordinates must be finite.", code="vision.out_of_bounds")
    if not (0.0 <= x < image_width and 0.0 <= y < image_height):
        raise VisionProtocolError(
            "Coordinates fall outside the captured image bounds.",
            code="vision.out_of_bounds",
        )


def parse_step_proposal(
    raw_text: str,
    *,
    image_width: int,
    image_height: int,
) -> VisionStepProposal:
    """Parse and validate a multi-step vision action proposal."""
    snippet = _extract_json_object(raw_text)
    try:
        proposal = VisionStepProposal.model_validate_json(snippet)
    except ValidationError as exc:
        raise VisionProtocolError(
            "Vision model reply did not match the step proposal schema.",
            code="vision.invalid_proposal",
        ) from exc

    if proposal.action in {"refuse", "done"}:
        return proposal
    if proposal.action in {"click", "double_click", "right_click", "scroll"}:
        if proposal.candidates != 1:
            return VisionStepProposal(
                action="refuse",
                candidates=proposal.candidates,
                reason=proposal.reason or "Target is ambiguous or missing.",
            )
        _validate_in_bounds(
            proposal.x,
            proposal.y,
            image_width=image_width,
            image_height=image_height,
        )
        return proposal
    if proposal.action == "drag":
        _validate_in_bounds(
            proposal.x,
            proposal.y,
            image_width=image_width,
            image_height=image_height,
        )
        _validate_in_bounds(
            proposal.to_x,
            proposal.to_y,
            image_width=image_width,
            image_height=image_height,
        )
        return proposal
    if proposal.action in {"type_text", "paste_text"}:
        if not proposal.text:
            raise VisionProtocolError(
                f"{proposal.action} omitted text.",
                code="vision.invalid_proposal",
            )
        return proposal
    if proposal.action == "hotkey":
        if not proposal.combo:
            raise VisionProtocolError("hotkey omitted combo.", code="vision.invalid_proposal")
        return proposal
    return proposal


def _read_jsonl_frame(fd: int, deadline: float) -> bytes:
    data = bytearray()
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            raise VisionProtocolError(
                "Vision helper timed out waiting for a reply.",
                code="vision.timeout",
            )
        chunk = os.read(fd, _MAX_FRAME_BYTES + 1 - len(data))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) >= _MAX_FRAME_BYTES or b"\n" in chunk:
            break
    if len(data) > _MAX_FRAME_BYTES or not data.endswith(b"\n") or data.count(b"\n") != 1:
        raise VisionProtocolError(
            "Vision helper sent a malformed JSONL frame.",
            code="vision.invalid_frame",
        )
    return bytes(data[:-1])


class VisionPipeClient:
    """Own one native Swift vision peer subprocess over newline-delimited JSON."""

    def __init__(self, command: Sequence[str], *, timeout: float = 15.0) -> None:
        if sys.platform not in {"darwin", "linux"}:
            raise VisionProtocolError("Vision helper pipes require macOS or Linux.")
        if not command or not Path(command[0]).is_absolute():
            raise VisionProtocolError("Pass an absolute path to the local vision helper.")
        try:
            self._process = subprocess.Popen(  # noqa: S603 - Caller supplies the local fixture binary.
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise VisionProtocolError("Could not launch the local vision helper.") from exc
        self._timeout = timeout
        self._closed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the pipe and terminate the local fixture cleanly."""
        if self._closed:
            return
        self._closed = True
        for handle in (self._process.stdin, self._process.stdout, self._process.stderr):
            if handle is not None:
                handle.close()
        try:
            self._process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()

    def status(self) -> VisionStatus:
        """Return permission status, display scale, and canvas AX node count."""
        reply = self._exchange({"v": 1, "op": "status"})
        if not isinstance(reply, VisionStatus):
            raise VisionProtocolError("Unexpected reply to status.")
        return reply

    def benchmark_capture(
        self,
        *,
        samples: int = 30,
        capture_scale: float | None = None,
    ) -> CaptureBenchmarkReport:
        """Measure on-demand versus warm-stream capture without enabling Quartz input."""
        req: dict[str, object] = {"v": 1, "op": "benchmark_capture", "samples": samples}
        if capture_scale is not None:
            req["capture_scale"] = capture_scale
        reply = self._exchange(req)
        if not isinstance(reply, _BenchmarkReply):
            raise VisionProtocolError("Unexpected reply to benchmark_capture.")
        return reply.benchmark

    def list_windows(self, *, owner_contains: str | None = None) -> tuple[WindowSummary, ...]:
        """Return visible layer-0 application windows, optionally filtered by owner name."""
        req: dict[str, object] = {"v": 1, "op": "list_windows"}
        if owner_contains:
            req["owner_contains"] = owner_contains
        reply = self._exchange(req)
        if not isinstance(reply, WindowListReply):
            raise VisionProtocolError("Unexpected reply to list_windows.")
        return reply.windows

    def switch_window(self, *, pid: int, window_id: int) -> VisionClickResult:
        """Activate and bind the session to a different approved window."""
        reply = self._exchange({"v": 1, "op": "switch_window", "pid": pid, "window_id": window_id})
        if not isinstance(reply, VisionClickResult) or not reply.verified:
            raise VisionProtocolError("Unexpected reply to switch_window.")
        return reply

    def observe(
        self,
        *,
        mode: Literal["on_demand", "warm_stream"] = "on_demand",
        capture_scale: float | None = None,
        image_format: Literal["png", "jpeg"] = "png",
        jpeg_quality: float = 0.80,
        max_dimension: int | None = None,
    ) -> VisionObservation:
        """Capture one frame and return its one-use observation token and transform."""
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
        if not isinstance(reply, VisionObservation):
            raise VisionProtocolError("Unexpected reply to observe.")
        return reply

    def click(
        self,
        *,
        observation: UUID,
        x: float,
        y: float,
        button: Literal["left", "right", "double"] = "left",
        candidates: int = 1,
        verify_visual_change: bool = True,
    ) -> VisionClickResult:
        """Dispatch a verified Quartz click bound to one observation token."""
        reply = self._exchange(
            {
                "v": 1,
                "op": "click",
                "observation": str(observation),
                "x": x,
                "y": y,
                "button": button,
                "candidates": candidates,
                "verify_visual_change": verify_visual_change,
            }
        )
        if not isinstance(reply, VisionClickResult) or not reply.verified:
            raise VisionProtocolError("Unexpected reply to click.")
        return reply

    def drag(
        self,
        *,
        observation: UUID,
        x: float,
        y: float,
        to_x: float,
        to_y: float,
    ) -> VisionClickResult:
        """Dispatch an interpolated Quartz drag bound to one observation token."""
        reply = self._exchange(
            {
                "v": 1,
                "op": "drag",
                "observation": str(observation),
                "x": x,
                "y": y,
                "to_x": to_x,
                "to_y": to_y,
            }
        )
        if not isinstance(reply, VisionClickResult) or not reply.verified:
            raise VisionProtocolError("Unexpected reply to drag.")
        return reply

    def scroll(
        self,
        *,
        observation: UUID,
        x: float,
        y: float,
        delta_x: int = 0,
        delta_y: int = 0,
    ) -> VisionClickResult:
        """Dispatch a Quartz pixel scroll bound to one observation token."""
        reply = self._exchange(
            {
                "v": 1,
                "op": "scroll",
                "observation": str(observation),
                "x": x,
                "y": y,
                "delta_x": delta_x,
                "delta_y": delta_y,
            }
        )
        if not isinstance(reply, VisionClickResult) or not reply.verified:
            raise VisionProtocolError("Unexpected reply to scroll.")
        return reply

    def type_text(self, *, observation: UUID, text: str) -> VisionClickResult:
        """Type Unicode text into the verified frontmost window."""
        reply = self._exchange(
            {
                "v": 1,
                "op": "type_text",
                "observation": str(observation),
                "text": text,
            }
        )
        if not isinstance(reply, VisionClickResult) or not reply.verified:
            raise VisionProtocolError("Unexpected reply to type_text.")
        return reply

    def paste_text(self, *, observation: UUID, text: str) -> VisionClickResult:
        """Paste exact text via Cmd+V while preserving the user's NSPasteboard."""
        reply = self._exchange(
            {
                "v": 1,
                "op": "paste_text",
                "observation": str(observation),
                "text": text,
            }
        )
        if not isinstance(reply, VisionClickResult) or not reply.verified:
            raise VisionProtocolError("Unexpected reply to paste_text.")
        return reply

    def hotkey(self, *, observation: UUID, combo: str) -> VisionClickResult:
        """Send a macOS hotkey chord to the verified frontmost window."""
        reply = self._exchange(
            {
                "v": 1,
                "op": "hotkey",
                "observation": str(observation),
                "combo": combo,
            }
        )
        if not isinstance(reply, VisionClickResult) or not reply.verified:
            raise VisionProtocolError("Unexpected reply to hotkey.")
        return reply

    def release(self) -> VisionClickResult:
        """Release all held mouse buttons and modifier keys."""
        reply = self._exchange({"v": 1, "op": "release"})
        if not isinstance(reply, VisionClickResult) or not reply.verified:
            raise VisionProtocolError("Unexpected reply to release.")
        return reply

    def read_counter(self) -> FixtureReadback:
        """Read independent ground-truth press counters from the fixture."""
        reply = self._exchange({"v": 1, "op": "read_counter"})
        if not isinstance(reply, FixtureReadback):
            raise VisionProtocolError("Unexpected reply to read_counter.")
        return reply

    def mutate_fixture(
        self,
        mutation: Literal[
            "reset",
            "move_target",
            "set_ambiguous",
            "set_occluded",
            "clear_occluded",
        ],
    ) -> FixtureReadback:
        """Apply a test-only layout change to the fixture window."""
        reply = self._exchange({"v": 1, "op": "mutate_fixture", "mutation": mutation})
        if not isinstance(reply, FixtureReadback):
            raise VisionProtocolError("Unexpected reply to mutate_fixture.")
        return reply

    def _exchange(
        self,
        request: dict[str, object],
    ) -> (
        VisionStatus
        | VisionObservation
        | VisionClickResult
        | _BenchmarkReply
        | WindowListReply
        | FixtureReadback
    ):
        if self._closed:
            raise VisionProtocolError("Vision session is closed.")
        payload = json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n"
        stdin, stdout = self._process.stdin, self._process.stdout
        if stdin is None or stdout is None:
            raise VisionProtocolError("Vision helper pipe is unavailable.")
        deadline = time.monotonic() + self._timeout
        try:
            stdin.write(payload)
            stdin.flush()
            frame = _read_jsonl_frame(stdout.fileno(), deadline)
            reply = _REPLY_ADAPTER.validate_json(frame)
        except (OSError, ValidationError) as exc:
            raise VisionProtocolError(f"Vision helper exchange failed: {exc}") from exc
        if isinstance(reply, _RefusedReply):
            raise VisionProtocolError(
                f"Vision helper refused the operation: {reply.error}.",
                code=f"vision.{reply.error}",
            )
        return reply
