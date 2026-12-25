"""Opt-in local macOS vision desktop session enforcing scope and ADR-0011 receipts."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType
    from uuid import UUID

from hachi.core.devices._desktop_receipts import (
    DesktopActionReceipt,
    DesktopApprovalScope,
    DesktopControlMode,
    DesktopEffectStatus,
    DesktopReceiptContext,
    DesktopReceiptOutcome,
    DesktopReceiptTarget,
    DesktopReceiptVerification,
    InMemoryReceiptSink,
    ReceiptSink,
    build_desktop_receipt,
)
from hachi.core.devices._desktop_vision_protocol import (
    DesktopActionResult,
    DesktopClickRequest,
    DesktopDisplaySummary,
    DesktopObserveRequest,
    DesktopStepProposal,
    DesktopVisionError,
    DesktopVisionObservation,
    DesktopVisionStatus,
    DesktopVisionTransport,
    DesktopWindowSummary,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DesktopSessionConfig:
    """Configuration for one opt-in local macOS desktop vision session."""

    scope: DesktopApprovalScope
    mode: DesktopControlMode = DesktopControlMode.VISION
    session_id: str | None = None
    turn_id: str | None = None
    initial_target: DesktopReceiptTarget | None = None
    cleanup_frames: bool = True


@dataclass(frozen=True, slots=True)
class _AuditSpec:
    operation: str
    target: DesktopReceiptTarget
    reason: str
    input_fields: dict[str, object]
    verify_required: bool = False


def _unlink_frame(path_str: str | None) -> None:
    if not path_str:
        return
    try:
        Path(path_str).unlink(missing_ok=True)
    except OSError:
        logger.debug("Could not remove temporary vision frame %s", path_str)


class DesktopVisionSession:
    """Opt-in local desktop vision session enforcing approval scope and ADR-0011 receipts.

    Read-only methods (``status``, ``list_windows``, ``observe``) emit no receipts.
    Every side-effecting action emits exactly one redacted :class:`DesktopActionReceipt`,
    including calls denied by policy, cancelled by ``stop()``, or refused by the helper.
    """

    def __init__(
        self,
        transport: DesktopVisionTransport,
        *,
        config: DesktopSessionConfig,
        receipt_sink: ReceiptSink | None = None,
    ) -> None:
        self._transport = transport
        self._config = config
        self._sink: ReceiptSink = (
            receipt_sink if receipt_sink is not None else InMemoryReceiptSink()
        )
        self._target = config.initial_target or DesktopReceiptTarget(
            kind="desktop_window",
            target_id="window:unattached",
            label="unattached",
        )
        self._last_frame_path: str | None = None
        self._actions_attempted = 0
        self._stopped = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def mode(self) -> DesktopControlMode:
        """Return the configured desktop control mode."""
        return self._config.mode

    @property
    def is_stopped(self) -> bool:
        """Return whether ``stop()`` has permanently halted this session."""
        return self._stopped

    @property
    def receipt_sink(self) -> ReceiptSink:
        """Return the ADR-0011 receipt sink attached to this session."""
        return self._sink

    def status(self) -> DesktopVisionStatus:
        """Read permission and window status without recording a receipt."""
        return self._transport.status()

    def list_windows(
        self,
        *,
        owner_contains: str | None = None,
    ) -> tuple[DesktopWindowSummary, ...]:
        """List visible layer-0 windows without recording a receipt."""
        return self._transport.list_windows(owner_contains=owner_contains)

    def list_displays(self) -> tuple[DesktopDisplaySummary, ...]:
        """List active macOS displays without recording a receipt."""
        return self._transport.list_displays()

    def observe(
        self,
        request: DesktopObserveRequest | None = None,
    ) -> DesktopVisionObservation:
        """Capture one window frame and clean up the previous temporary frame."""
        if self._stopped:
            raise DesktopVisionError(
                "Desktop session was stopped. Start a new session to observe again.",
                code="desktop.session_stopped",
            )
        obs = self._transport.observe(request or DesktopObserveRequest())
        self._rotate_frame(obs.image_path)
        return obs

    def observe_display(
        self,
        request: DesktopObserveRequest | None = None,
    ) -> DesktopVisionObservation:
        """Capture one full-display frame when full-display mode is explicitly approved."""
        if self._stopped:
            raise DesktopVisionError(
                "Desktop session was stopped. Start a new session to observe again.",
                code="desktop.session_stopped",
            )
        if not self._config.scope.allow_full_display:
            raise DesktopVisionError(
                "Full-display capture is disabled for this desktop session.",
                code="desktop.full_display_disallowed",
            )
        opts = request or DesktopObserveRequest(max_dimension=1440)
        obs = self._transport.observe_display(opts)
        display_label = (
            f"display:{opts.display_id}" if opts.display_id is not None else "display:main"
        )
        self._target = DesktopReceiptTarget(
            kind="desktop_display",
            target_id=display_label,
            label=display_label,
        )
        self._rotate_frame(obs.image_path)
        return obs

    def _rotate_frame(self, new_path: str) -> None:
        if (
            self._config.cleanup_frames
            and self._last_frame_path
            and self._last_frame_path != new_path
        ):
            _unlink_frame(self._last_frame_path)
        self._last_frame_path = new_path

    def switch_window(
        self,
        window: DesktopWindowSummary,
        *,
        reason: str = "Switch to approved desktop window",
    ) -> DesktopActionReceipt:
        """Switch to an approved visible window and record an ADR-0011 receipt."""
        target = DesktopReceiptTarget(
            kind="desktop_window",
            target_id=f"pid:{window.pid}:wid:{window.window_id}",
            label=f"{window.owner}: {window.title}" if window.title else window.owner,
        )
        spec = _AuditSpec(
            operation="switch_window",
            target=target,
            reason=reason,
            input_fields={
                "pid": window.pid,
                "window_id": window.window_id,
                "owner": window.owner,
            },
            verify_required=True,
        )
        if self._stopped:
            return self._deny_and_raise(
                spec,
                outcome=DesktopReceiptOutcome(
                    policy_decision="allowed",
                    effect_status="cancelled",
                    verification=DesktopReceiptVerification(status="not_required", required=False),
                    error_code="desktop.session_stopped",
                ),
                detail="Desktop session was stopped.",
            )
        if not self._config.scope.is_window_approved(
            owner=window.owner, window_id=window.window_id
        ):
            return self._deny_and_raise(
                spec,
                outcome=DesktopReceiptOutcome(
                    policy_decision="denied",
                    effect_status="denied",
                    verification=DesktopReceiptVerification(status="not_required", required=False),
                    error_code="desktop.unapproved_app",
                ),
                detail=(
                    f"Window {window.owner!r} ({window.window_id}) is outside the approved scope."
                ),
            )
        receipt = self._run_audited(
            spec,
            lambda: self._transport.switch_window(pid=window.pid, window_id=window.window_id),
        )
        self._target = target
        return receipt

    def execute_step(
        self,
        observation: DesktopVisionObservation,
        proposal: DesktopStepProposal,
        *,
        verify_visual_change: bool = True,
    ) -> DesktopActionReceipt:
        """Execute one validated step proposal under scope checks and ADR-0011 receipts."""
        if proposal.action in {"done", "refuse"}:
            raise DesktopVisionError(
                f"Cannot dispatch terminal proposal action {proposal.action!r}.",
                code="desktop.invalid_proposal",
            )
        self._check_action_policy(observation, proposal)
        call, input_fields, verify_required = self._build_step_dispatch(
            observation,
            proposal,
            verify_visual_change=verify_visual_change,
        )
        spec = _AuditSpec(
            operation=proposal.action,
            target=self._target,
            reason=proposal.reason or proposal.action,
            input_fields=input_fields,
            verify_required=verify_required,
        )
        return self._run_audited(spec, call)

    def stop(self, *, reason: str = "Session stopped by user") -> DesktopActionReceipt:
        """Halt the session immediately, release held inputs, and refuse future actions."""
        self._stopped = True
        context = DesktopReceiptContext(
            target=self._target,
            session_id=self._config.session_id,
            turn_id=self._config.turn_id,
            actor="user",
        )
        try:
            res = self._transport.release()
            outcome = DesktopReceiptOutcome(
                policy_decision="allowed",
                effect_status="succeeded",
                verification=DesktopReceiptVerification(status="not_required", required=False),
                dispatch_ms=res.dispatch_verify_ms,
            )
        except DesktopVisionError as exc:
            outcome = DesktopReceiptOutcome(
                policy_decision="allowed",
                effect_status="failed",
                verification=DesktopReceiptVerification(status="error", required=False, error=1),
                error_code=exc.code,
            )
        receipt = build_desktop_receipt(
            operation="release",
            reason=reason,
            input_fields={"action": "stop_release"},
            context=context,
            outcome=outcome,
        )
        self._sink.record(receipt)
        return receipt

    def close(self) -> None:
        """Clean up temporary screenshots and close the underlying helper transport."""
        if self._config.cleanup_frames:
            _unlink_frame(self._last_frame_path)
            self._last_frame_path = None
        self._transport.close()

    def _check_action_policy(
        self,
        observation: DesktopVisionObservation,
        proposal: DesktopStepProposal,
    ) -> None:
        if proposal.action in {"type_text", "hotkey"} and not self._config.scope.allow_keyboard:
            spec = _AuditSpec(
                operation=proposal.action,
                target=self._target,
                reason=proposal.reason or proposal.action,
                input_fields={
                    "observation": str(observation.observation),
                    "action": proposal.action,
                },
            )
            self._deny_and_raise(
                spec,
                outcome=DesktopReceiptOutcome(
                    policy_decision="denied",
                    effect_status="denied",
                    verification=DesktopReceiptVerification(status="not_required", required=False),
                    error_code="desktop.keyboard_disallowed",
                ),
                detail="Keyboard actions are disabled for this desktop session.",
            )
        if proposal.action == "paste_text" and not self._config.scope.allow_paste:
            spec = _AuditSpec(
                operation="paste_text",
                target=self._target,
                reason=proposal.reason or "paste_text",
                input_fields={"observation": str(observation.observation), "action": "paste_text"},
            )
            self._deny_and_raise(
                spec,
                outcome=DesktopReceiptOutcome(
                    policy_decision="denied",
                    effect_status="denied",
                    verification=DesktopReceiptVerification(status="not_required", required=False),
                    error_code="desktop.paste_disallowed",
                ),
                detail="Paste actions are disabled for this desktop session.",
            )

    def _build_step_dispatch(
        self,
        observation: DesktopVisionObservation,
        proposal: DesktopStepProposal,
        *,
        verify_visual_change: bool,
    ) -> tuple[Callable[[], DesktopActionResult], dict[str, object], bool]:
        obs_id = observation.observation
        base: dict[str, object] = {
            "observation": str(obs_id),
            "frame_generation": observation.frame_generation,
            "action": proposal.action,
        }
        if proposal.action in {"click", "double_click", "right_click"}:
            return self._build_click_dispatch(
                obs_id, proposal, base, verify_visual_change=verify_visual_change
            )
        if proposal.action == "drag":
            if (
                proposal.x is None
                or proposal.y is None
                or proposal.to_x is None
                or proposal.to_y is None
            ):
                raise DesktopVisionError(
                    "Drag proposal requires x, y, to_x, and to_y.",
                    code="desktop.invalid_proposal",
                )
            x0, y0, x1, y1 = proposal.x, proposal.y, proposal.to_x, proposal.to_y
            base.update(
                {"x": round(x0, 2), "y": round(y0, 2), "to_x": round(x1, 2), "to_y": round(y1, 2)}
            )
            return (
                lambda: self._transport.drag(observation=obs_id, x=x0, y=y0, to_x=x1, to_y=y1),
                base,
                False,
            )
        if proposal.action == "scroll":
            if proposal.x is None or proposal.y is None:
                raise DesktopVisionError(
                    "Scroll proposal requires x and y.",
                    code="desktop.invalid_proposal",
                )
            px, py, dx, dy = proposal.x, proposal.y, proposal.delta_x, proposal.delta_y
            base.update({"x": round(px, 2), "y": round(py, 2), "delta_x": dx, "delta_y": dy})
            return (
                lambda: self._transport.scroll(
                    observation=obs_id, x=px, y=py, delta_x=dx, delta_y=dy
                ),
                base,
                False,
            )
        if proposal.action in {"type_text", "paste_text"}:
            if not proposal.text:
                raise DesktopVisionError(
                    f"{proposal.action} proposal requires non-empty text.",
                    code="desktop.invalid_proposal",
                )
            text = proposal.text
            base["text_len"] = len(text)
            if proposal.action == "paste_text":
                return (
                    lambda: self._transport.paste_text(observation=obs_id, text=text),
                    base,
                    False,
                )
            return (lambda: self._transport.type_text(observation=obs_id, text=text), base, False)
        if not proposal.combo:
            raise DesktopVisionError(
                "Hotkey proposal requires a non-empty key combo.",
                code="desktop.invalid_proposal",
            )
        combo = proposal.combo
        base["combo"] = combo
        return (lambda: self._transport.hotkey(observation=obs_id, combo=combo), base, False)

    def _build_click_dispatch(
        self,
        obs_id: UUID,
        proposal: DesktopStepProposal,
        base: dict[str, object],
        *,
        verify_visual_change: bool,
    ) -> tuple[Callable[[], DesktopActionResult], dict[str, object], bool]:
        if proposal.x is None or proposal.y is None:
            raise DesktopVisionError(
                "Click proposal requires x and y.",
                code="desktop.invalid_proposal",
            )
        button: Literal["left", "right", "double"] = (
            "double"
            if proposal.action == "double_click"
            else ("right" if proposal.action == "right_click" else "left")
        )
        req = DesktopClickRequest(
            observation=obs_id,
            x=proposal.x,
            y=proposal.y,
            button=button,
            candidates=proposal.candidates,
            verify_visual_change=verify_visual_change,
        )
        base.update({"x": round(req.x, 2), "y": round(req.y, 2), "button": button})
        return (lambda: self._transport.click(req), base, verify_visual_change)

    def _run_audited(
        self,
        spec: _AuditSpec,
        call: Callable[[], DesktopActionResult],
    ) -> DesktopActionReceipt:
        if self._stopped:
            return self._deny_and_raise(
                spec,
                outcome=DesktopReceiptOutcome(
                    policy_decision="allowed",
                    effect_status="cancelled",
                    verification=DesktopReceiptVerification(status="not_required", required=False),
                    error_code="desktop.session_stopped",
                ),
                detail="Desktop session was stopped. Start a new session to act again.",
            )
        if (
            self._config.scope.max_actions > 0
            and self._actions_attempted >= self._config.scope.max_actions
        ):
            return self._deny_and_raise(
                spec,
                outcome=DesktopReceiptOutcome(
                    policy_decision="denied",
                    effect_status="denied",
                    verification=DesktopReceiptVerification(status="not_required", required=False),
                    error_code="desktop.action_limit_reached",
                ),
                detail=(
                    f"Session reached its maximum of {self._config.scope.max_actions} "
                    "desktop actions."
                ),
            )
        self._actions_attempted += 1
        context = DesktopReceiptContext(
            target=spec.target,
            session_id=self._config.session_id,
            turn_id=self._config.turn_id,
        )
        try:
            result = call()
        except DesktopVisionError as exc:
            status: DesktopEffectStatus = (
                "cancelled" if exc.code == "desktop.user_interrupted" else "failed"
            )
            verification = DesktopReceiptVerification(
                status="failed" if exc.code == "desktop.unverified" else "error",
                required=spec.verify_required,
                failed=1 if exc.code == "desktop.unverified" else 0,
                error=0 if exc.code == "desktop.unverified" else 1,
            )
            receipt = build_desktop_receipt(
                operation=spec.operation,
                reason=spec.reason,
                input_fields=spec.input_fields,
                context=context,
                outcome=DesktopReceiptOutcome(
                    policy_decision="allowed",
                    effect_status=status,
                    verification=verification,
                    error_code=exc.code,
                ),
            )
            self._sink.record(receipt)
            raise

        verification = (
            DesktopReceiptVerification(status="passed", required=True, passed=1)
            if spec.verify_required
            else DesktopReceiptVerification(status="not_required", required=False)
        )
        receipt = build_desktop_receipt(
            operation=spec.operation,
            reason=spec.reason,
            input_fields=spec.input_fields,
            context=context,
            outcome=DesktopReceiptOutcome(
                policy_decision="allowed",
                effect_status="succeeded",
                verification=verification,
                dispatch_ms=result.dispatch_verify_ms,
            ),
        )
        self._sink.record(receipt)
        return receipt

    def _deny_and_raise(
        self,
        spec: _AuditSpec,
        *,
        outcome: DesktopReceiptOutcome,
        detail: str,
    ) -> DesktopActionReceipt:
        receipt = build_desktop_receipt(
            operation=spec.operation,
            reason=spec.reason,
            input_fields=spec.input_fields,
            context=DesktopReceiptContext(
                target=spec.target,
                session_id=self._config.session_id,
                turn_id=self._config.turn_id,
            ),
            outcome=outcome,
        )
        self._sink.record(receipt)
        raise DesktopVisionError(detail, code=outcome.error_code or "desktop.denied")
