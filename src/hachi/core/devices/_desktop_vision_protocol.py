"""Wire models, coordinate transforms, and transport protocol for macOS vision."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, model_validator

from hachi.core.errors import DesktopError

_MAX_TEXT_BYTES = 512
_MAX_PASTE_TEXT_BYTES = 16384


class DesktopVisionError(DesktopError):
    """Raised when the macOS vision helper, transport, or policy rejects an action."""


class DesktopWindowFrame(BaseModel):
    """Top-left CoreGraphics desktop bounds of a window or display in points."""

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


class DesktopDisplaySummary(BaseModel):
    """Active macOS display geometry and Retina backing scale."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    display_id: int
    is_main: StrictBool
    backing_scale: float
    bounds: DesktopWindowFrame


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
class DesktopObserveRequest:
    """Capture parameters for one window or full-display observation."""

    mode: Literal["on_demand", "warm_stream"] = "warm_stream"
    capture_scale: float | None = None
    image_format: Literal["png", "jpeg"] = "jpeg"
    jpeg_quality: float = 0.75
    max_dimension: int | None = 1280
    display_id: int | None = None


@dataclass(frozen=True, slots=True)
class DesktopClickRequest:
    """Validated parameters for a Quartz click bound to one observation."""

    observation: UUID
    x: float
    y: float
    button: Literal["left", "right", "double"] = "left"
    candidates: int = 1
    verify_visual_change: bool = True


@dataclass(frozen=True, slots=True)
class DesktopInspectRegionRequest:
    """Parameters for a high-resolution Retina crop of the active observation."""

    x: float
    y: float
    width: float
    height: float
    observation: UUID | None = None
    image_format: Literal["png", "jpeg"] = "jpeg"
    jpeg_quality: float = 0.85


class DesktopWaitResult(_WireFrame):
    """Reply returned by a settle wait on the warm capture stream."""

    changed: bool
    elapsed_ms: float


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
    text: Annotated[str | None, Field(max_length=_MAX_PASTE_TEXT_BYTES)] = None
    combo: Annotated[str | None, Field(max_length=64)] = None
    candidates: Annotated[int, Field(ge=0)] = 1
    answer: Annotated[str, Field(max_length=256)] = ""
    reason: Annotated[str, Field(max_length=256)] = ""

    @model_validator(mode="after")
    def _enforce_action_text_budget(self) -> DesktopStepProposal:
        if self.text is None:
            return self
        limit = _MAX_PASTE_TEXT_BYTES if self.action == "paste_text" else _MAX_TEXT_BYTES
        if len(self.text.encode("utf-8")) > limit:
            raise ValueError(f"Text for {self.action} exceeds the {limit}-byte UTF-8 limit.")
        return self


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

    def list_displays(self) -> tuple[DesktopDisplaySummary, ...]:
        """List active macOS displays with desktop bounds and Retina scale."""

    def switch_window(self, *, pid: int, window_id: int) -> DesktopActionResult:
        """Activate and bind the helper to another window."""

    def observe(
        self,
        request: DesktopObserveRequest | None = None,
    ) -> DesktopVisionObservation:
        """Capture one frame of the active window."""

    def observe_display(
        self,
        request: DesktopObserveRequest | None = None,
    ) -> DesktopVisionObservation:
        """Capture one full-display frame including Menu Bar and Dock."""

    def rearm(
        self,
        *,
        scope: Literal["window", "display"] = "window",
        display_id: int | None = None,
        capture_scale: float | None = None,
        max_dimension: int | None = None,
    ) -> DesktopVisionObservation:
        """Issue a fresh one-use observation token without encoding an image to disk."""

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

    def launch_app(self, *, app: str) -> DesktopWindowSummary:
        """Launch or activate a macOS application and switch target to its window."""

    def inspect_region(
        self,
        request: DesktopInspectRegionRequest,
    ) -> DesktopVisionObservation:
        """Capture a high-resolution Retina crop of a sub-region of the active observation."""

    def wait(self, *, timeout_ms: int = 500) -> DesktopWaitResult:
        """Wait for a warm-stream repaint or until timeout while checking preemption."""

    def symbolic_hotkey(self, *, observation: UUID, name: str) -> DesktopActionResult:
        """Dispatch a semantic macOS navigation shortcut mapped locally."""

    def set_overlay_state(
        self,
        *,
        state: Literal["idle", "heard", "thinking", "acting", "speaking", "stopped"],
        caption: str | None = None,
        mic_level: float | None = None,
    ) -> DesktopActionResult:
        """Update the optional Aurora orb HUD state without recording a receipt."""

    def release(self) -> DesktopActionResult:
        """Release all held mouse buttons and modifier keys."""

    def close(self) -> None:
        """Close the transport and clean up its local resources."""
