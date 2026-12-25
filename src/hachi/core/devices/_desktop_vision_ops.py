"""Higher-level desktop vision operations: batching, high-res inspect, and app launch.

Separated from ``_desktop_vision.py`` so each core device module stays well
below the 600-line ceiling while enforcing the same approval-scope checks and
ADR-0011 receipts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from hachi.core.devices._desktop_receipts import (
    DesktopActionReceipt,
    DesktopReceiptOutcome,
    DesktopReceiptTarget,
    DesktopReceiptVerification,
)
from hachi.core.devices._desktop_vision_protocol import (
    DesktopActionResult,
    DesktopInspectRegionRequest,
    DesktopObserveRequest,
    DesktopStepProposal,
    DesktopVisionError,
    DesktopVisionObservation,
    DesktopWaitResult,
    DesktopWindowSummary,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from hachi.core.devices._desktop_vision import DesktopVisionSession

_MAX_BATCH_STEPS = 12
_RISKY_HOTKEYS = frozenset(
    {
        "cmd+backspace",
        "cmd+delete",
        "cmd+shift+backspace",
        "cmd+shift+delete",
        "cmd+return",
        "cmd+enter",
    }
)
_RISKY_REASON_WORDS = frozenset(
    {"delete", "remove permanently", "empty trash", "send message", "send email", "purchase", "pay"}
)


_SETTLE_BUDGET_MS: dict[str, int] = {
    "type_text": 50,
    "paste_text": 50,
    "scroll": 60,
    "click": 120,
    "double_click": 120,
    "right_click": 120,
    "drag": 120,
    "hotkey": 120,
    "symbolic_hotkey": 140,
    "switch_window": 140,
    "launch_app": 350,
}


def recommend_settle_ms(action: str) -> int:
    """Return an action-typed settle timeout in ms for post-action frame capture."""
    return _SETTLE_BUDGET_MS.get(action, 120)


def recommend_reasoning_effort(
    *,
    consecutive_failures: int = 0,
    repeated_target: bool = False,
) -> Literal["low", "medium"]:
    """Choose adaptive desktop reasoning effort, escalating on retries or dense targets."""
    if consecutive_failures >= 1 or repeated_target:
        return "medium"
    return "low"


def is_risky_desktop_action(
    *,
    action: str,
    combo: str | None = None,
    reason: str = "",
) -> bool:
    """Return whether an action matches high-risk delete/send patterns."""
    if action == "hotkey" and combo:
        normalized = "+".join(part.strip().lower() for part in combo.split("+") if part.strip())
        if normalized in _RISKY_HOTKEYS:
            return True
    lower_reason = reason.lower()
    return any(phrase in lower_reason for phrase in _RISKY_REASON_WORDS)


def require_risky_confirmation(
    session: DesktopVisionSession,
    *,
    operation: str,
    reason: str,
    combo: str | None = None,
    confirmed: bool = False,
) -> None:
    """Block unconfirmed high-risk actions when ``require_confirm_for_risky`` is enabled."""
    if not session._config.scope.require_confirm_for_risky or confirmed:
        return
    if not is_risky_desktop_action(action=operation, combo=combo, reason=reason):
        return
    from hachi.core.devices._desktop_vision import _AuditSpec

    spec = _AuditSpec(
        operation=operation,
        target=session._target,
        reason=reason or operation,
        input_fields={"combo": combo or "", "confirmed": False},
    )
    session._deny_and_raise(
        spec,
        outcome=DesktopReceiptOutcome(
            policy_decision="needs_approval",
            effect_status="denied",
            verification=DesktopReceiptVerification(status="not_required", required=False),
            error_code="desktop.confirmation_required",
        ),
        detail=(
            f"Desktop action '{operation}' requires explicit user confirmation "
            "(re-run with confirmed=true after user approval)."
        ),
    )


@dataclass(frozen=True, slots=True)
class DesktopBatchStep:
    """One ordered action inside a fail-fast desktop action batch."""

    action: Literal[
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
    ]
    x: float | None = None
    y: float | None = None
    to_x: float | None = None
    to_y: float | None = None
    delta_x: int = 0
    delta_y: int = 0
    text: str | None = None
    combo: str | None = None
    name: str | None = None
    timeout_ms: int = 350
    verify_visual_change: bool = False
    reason: str = ""


@dataclass(frozen=True, slots=True)
class DesktopBatchOptions:
    """Capture and settle options for :func:`run_desktop_action_batch`."""

    auto_observe: bool = True
    observe_scope: Literal["auto", "window", "display"] = "auto"
    settle_ms: int = 160
    max_dimension: int | None = None


@dataclass(frozen=True, slots=True)
class DesktopBatchResult:
    """Outcome of an ordered desktop action batch plus optional settled frame."""

    receipts: tuple[DesktopActionReceipt, ...]
    observation: DesktopVisionObservation | None = None
    stopped_index: int | None = None
    error_code: str | None = None
    error_message: str | None = None


def _is_app_approved(session: DesktopVisionSession, app_query: str) -> bool:
    scope = session._config.scope
    if scope.allow_full_display and not scope.approved_owners:
        return True
    normalized = app_query.strip().lower().removesuffix(".app")
    tail = normalized.rsplit(".", 1)[-1]
    return any(
        owner.strip().lower() in {normalized, tail} or normalized in owner.strip().lower()
        for owner in scope.approved_owners
    )


def launch_desktop_app(
    session: DesktopVisionSession,
    *,
    app: str,
    reason: str = "Launch or activate approved desktop application",
) -> tuple[DesktopWindowSummary, DesktopActionReceipt]:
    """Launch or activate a macOS app inside approval scope and switch target to it."""
    target = DesktopReceiptTarget(
        kind="desktop_window",
        target_id=f"app:{app.strip().lower()}",
        label=app.strip(),
    )
    from hachi.core.devices._desktop_vision import _AuditSpec

    spec = _AuditSpec(
        operation="launch_app",
        target=target,
        reason=reason,
        input_fields={"app": app.strip()},
    )
    if not _is_app_approved(session, app):
        session._deny_and_raise(
            spec,
            outcome=DesktopReceiptOutcome(
                policy_decision="denied",
                effect_status="denied",
                verification=DesktopReceiptVerification(status="not_required", required=False),
                error_code="desktop.app_not_approved",
            ),
            detail=f"Application '{app}' is outside the approved desktop scope.",
        )

    launched: list[DesktopWindowSummary] = []

    def _call() -> DesktopActionResult:
        win = session._transport.launch_app(app=app)
        launched.append(win)
        return DesktopActionResult(verified=True, dispatch_verify_ms=0.0)

    receipt = session._run_audited(spec, _call)
    win = launched[0]
    session._target = DesktopReceiptTarget(
        kind="desktop_window",
        target_id=f"window:{win.window_id}",
        label=f"{win.owner}: {win.title}" if win.title else win.owner,
    )
    return win, receipt


def inspect_desktop_region(
    session: DesktopVisionSession,
    request: DesktopInspectRegionRequest,
) -> DesktopVisionObservation:
    """Capture a high-resolution Retina crop without recording an action receipt."""
    if session.is_stopped:
        raise DesktopVisionError(
            "Desktop session was stopped. Start a new session to inspect again.",
            code="desktop.session_stopped",
        )
    obs = session._transport.inspect_region(request)
    session._rotate_frame(obs.image_path)
    return obs


def wait_for_desktop_settle(
    session: DesktopVisionSession,
    *,
    timeout_ms: int = 500,
) -> DesktopWaitResult:
    """Wait for a warm-stream repaint or timeout without recording an action receipt."""
    if session.is_stopped:
        raise DesktopVisionError(
            "Desktop session was stopped. Start a new session to wait.",
            code="desktop.session_stopped",
        )
    return session._transport.wait(timeout_ms=timeout_ms)


def set_desktop_overlay_state(
    session: DesktopVisionSession,
    *,
    state: Literal["idle", "heard", "thinking", "acting", "speaking", "stopped"],
    caption: str | None = None,
    mic_level: float | None = None,
) -> None:
    """Update the helper's Aurora orb state without emitting an ADR-0011 receipt."""
    session._transport.set_overlay_state(state=state, caption=caption, mic_level=mic_level)


def run_symbolic_hotkey(
    session: DesktopVisionSession,
    *,
    observation: UUID,
    name: str,
    reason: str = "Dispatch semantic macOS navigation shortcut",
) -> DesktopActionReceipt:
    """Dispatch a semantic macOS shortcut with keyboard policy checks and receipt."""
    from hachi.core.devices._desktop_vision import _AuditSpec

    spec = _AuditSpec(
        operation="symbolic_hotkey",
        target=session._target,
        reason=reason,
        input_fields={"observation": str(observation), "name": name},
    )
    if not session._config.scope.allow_keyboard:
        return session._deny_and_raise(
            spec,
            outcome=DesktopReceiptOutcome(
                policy_decision="denied",
                effect_status="denied",
                verification=DesktopReceiptVerification(status="not_required", required=False),
                error_code="desktop.keyboard_disallowed",
            ),
            detail="Keyboard actions are disabled for this desktop session.",
        )
    return session._run_audited(
        spec,
        lambda: session._transport.symbolic_hotkey(observation=observation, name=name),
    )


def _resolve_scope(
    session: DesktopVisionSession,
    scope: Literal["auto", "window", "display"],
) -> Literal["window", "display"]:
    if scope == "auto":
        return "display" if session._target.kind == "desktop_display" else "window"
    return scope


def _observe_current_scope(
    session: DesktopVisionSession,
    *,
    scope: Literal["auto", "window", "display"],
    max_dimension: int | None,
) -> DesktopVisionObservation:
    resolved = _resolve_scope(session, scope)
    if resolved == "display":
        req = DesktopObserveRequest(
            mode="warm_stream",
            image_format="jpeg",
            max_dimension=max_dimension or 1440,
        )
        return session.observe_display(req)
    req = DesktopObserveRequest(
        mode="warm_stream",
        image_format="jpeg",
        max_dimension=max_dimension or 1280,
    )
    return session.observe(req)


def _rearm_current_scope(
    session: DesktopVisionSession,
    *,
    scope: Literal["auto", "window", "display"],
    max_dimension: int | None,
) -> DesktopVisionObservation:
    resolved = _resolve_scope(session, scope)
    if resolved == "display" and not session._config.scope.allow_full_display:
        raise DesktopVisionError(
            "Full-display capture is disabled for this desktop session.",
            code="desktop.full_display_disallowed",
        )
    return session._transport.rearm(
        scope=resolved,
        max_dimension=max_dimension or (1440 if resolved == "display" else 1280),
    )


def _dispatch_batch_step(
    session: DesktopVisionSession,
    step: DesktopBatchStep,
    obs: DesktopVisionObservation,
) -> DesktopActionReceipt | None:
    if step.action == "wait":
        wait_for_desktop_settle(session, timeout_ms=step.timeout_ms)
        return None
    if step.action == "symbolic_hotkey":
        if not step.name:
            raise DesktopVisionError(
                "Batch step symbolic_hotkey requires a non-empty name.",
                code="desktop.invalid_request",
            )
        return run_symbolic_hotkey(
            session,
            observation=obs.observation,
            name=step.name,
            reason=step.reason or f"Symbolic hotkey {step.name}",
        )
    sx = (
        step.x
        if step.x is not None
        else (obs.image_width / 2.0 if step.action == "scroll" else None)
    )
    sy = (
        step.y
        if step.y is not None
        else (obs.image_height / 2.0 if step.action == "scroll" else None)
    )
    proposal = DesktopStepProposal(
        action=step.action,
        x=sx,
        y=sy,
        to_x=step.to_x,
        to_y=step.to_y,
        delta_x=step.delta_x,
        delta_y=step.delta_y,
        text=step.text,
        combo=step.combo,
        reason=step.reason,
    )
    return session.execute_step(
        obs,
        proposal,
        verify_visual_change=step.verify_visual_change,
    )


def _safe_post_observe(
    session: DesktopVisionSession,
    opts: DesktopBatchOptions,
    *,
    error_code: str | None = None,
) -> DesktopVisionObservation | None:
    if not opts.auto_observe or session.is_stopped or error_code == "desktop.user_interrupted":
        return None
    try:
        if error_code is None and opts.settle_ms > 0:
            wait_for_desktop_settle(session, timeout_ms=opts.settle_ms)
        return _observe_current_scope(
            session, scope=opts.observe_scope, max_dimension=opts.max_dimension
        )
    except DesktopVisionError:
        return None


def run_desktop_action_batch(
    session: DesktopVisionSession,
    *,
    observation: DesktopVisionObservation,
    steps: Sequence[DesktopBatchStep],
    options: DesktopBatchOptions | None = None,
) -> DesktopBatchResult:
    """Execute an ordered sequence of desktop actions fail-fast and capture one settled frame.

    Each step still binds to a fresh one-use observation token (re-observing the
    warm stream between steps in ~0 ms) so DisplayFrameFence, SecureInputFocus,
    and PhysicalInputMonitor remain enforced on every individual event.
    """
    if not steps or len(steps) > _MAX_BATCH_STEPS:
        raise DesktopVisionError(
            f"Action batch must contain between 1 and {_MAX_BATCH_STEPS} steps.",
            code="desktop.invalid_request",
        )

    opts = options or DesktopBatchOptions()
    receipts: list[DesktopActionReceipt] = []
    current_obs: DesktopVisionObservation | None = observation

    for idx, step in enumerate(steps):
        try:
            if step.action == "wait":
                wait_for_desktop_settle(session, timeout_ms=step.timeout_ms)
                continue
            if current_obs is None:
                current_obs = _rearm_current_scope(
                    session, scope=opts.observe_scope, max_dimension=opts.max_dimension
                )
            receipt = _dispatch_batch_step(session, step, current_obs)
            current_obs = None
            if receipt is not None:
                receipts.append(receipt)
        except DesktopVisionError as exc:
            post_obs = _safe_post_observe(session, opts, error_code=exc.code)
            return DesktopBatchResult(
                receipts=tuple(receipts),
                observation=post_obs,
                stopped_index=idx,
                error_code=exc.code,
                error_message=str(exc),
            )

    final_obs = _safe_post_observe(session, opts)
    return DesktopBatchResult(receipts=tuple(receipts), observation=final_obs)
