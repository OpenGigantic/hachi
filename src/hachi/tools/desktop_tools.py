"""Opt-in LLM-callable macOS desktop vision tools.

Exposes five tools on :class:`~hachi.core.agent.ToolRegistry`:

- ``desktop_list_windows`` (read-only; lists visible windows and active displays)
- ``desktop_observe`` (read-only; captures a window or approved full-display frame)
- ``desktop_inspect`` (read-only; captures a native 2x Retina crop of a sub-region)
- ``desktop_act`` (side-effecting; executes one action or an ordered action batch
  with ADR-0011 receipts and optional auto-observe of the settled frame)
- ``desktop_stop`` (halts the desktop session and releases held inputs)

Tools are disabled in the ``sandbox`` permission tier and require an explicitly
constructed :class:`~hachi.core.devices.DesktopVisionSession` with a caller-approved
:class:`~hachi.core.devices.DesktopApprovalScope`.
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from hachi.core.devices import (
    DesktopActionReceipt,
    DesktopBatchOptions,
    DesktopInspectRegionRequest,
    DesktopObserveRequest,
    DesktopStepProposal,
    DesktopVisionError,
    DesktopVisionObservation,
    DesktopVisionSession,
    InMemoryReceiptSink,
    inspect_desktop_region,
    launch_desktop_app,
    recommend_settle_ms,
    require_risky_confirmation,
    run_desktop_action_batch,
    run_symbolic_hotkey,
    wait_for_desktop_settle,
)
from hachi.tools._desktop_tool_blocks import (
    build_image_tool_result,
    format_batch_result,
    observation_meta,
    parse_batch_steps,
    receipt_meta,
)
from hachi.tools._desktop_tool_schemas import (
    DESKTOP_ACT_SCHEMA,
    DESKTOP_INSPECT_SCHEMA,
    DESKTOP_LIST_WINDOWS_SCHEMA,
    DESKTOP_OBSERVE_SCHEMA,
    DESKTOP_STOP_SCHEMA,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.agent import ToolRegistry, ToolResultBlocks

_BLOCKED_TIERS = {"sandbox"}


def _tier_blocked(gate: object | None) -> str | None:
    if gate is None:
        return None
    tier = getattr(gate, "tier", None)
    return str(tier) if tier in _BLOCKED_TIERS else None


def _json_error(
    code: str,
    message: str,
    *,
    receipt: DesktopActionReceipt | None = None,
    session: DesktopVisionSession | None = None,
) -> str:
    payload: dict[str, object] = {"ok": False, "code": code, "error": message}
    if receipt is not None:
        payload["receipt_id"] = receipt.receipt_id
        payload["effect_status"] = receipt.effect_status
    if code == "desktop.wrong_window" and session is not None:
        with contextlib.suppress(DesktopVisionError):
            payload["visible_windows"] = [w.model_dump() for w in session.list_windows()[:6]]
    return json.dumps(payload, separators=(",", ":"))


def _json_receipt(receipt: DesktopActionReceipt) -> str:
    return json.dumps({"ok": True, **receipt_meta(receipt)}, separators=(",", ":"))


def _latest_receipt(session: DesktopVisionSession) -> DesktopActionReceipt | None:
    sink = session.receipt_sink
    if isinstance(sink, InMemoryReceiptSink) and sink.receipts:
        return sink.receipts[-1]
    return None


def _auto_capture(
    session: DesktopVisionSession,
    *,
    last_obs: dict[UUID, DesktopVisionObservation],
    scope: Literal["window", "display"],
    settle_ms: int = 160,
) -> DesktopVisionObservation | None:
    if session.is_stopped:
        return None
    try:
        if settle_ms > 0:
            wait_for_desktop_settle(session, timeout_ms=settle_ms)
        if scope == "display":
            obs = session.observe_display(
                DesktopObserveRequest(mode="warm_stream", image_format="jpeg", max_dimension=1440)
            )
        else:
            obs = session.observe(
                DesktopObserveRequest(mode="warm_stream", image_format="jpeg", max_dimension=1280)
            )
    except DesktopVisionError:
        return None
    last_obs.clear()
    last_obs[obs.observation] = obs
    return obs


def _attach_post_frame(
    payload: dict[str, object],
    obs: DesktopVisionObservation | None,
    *,
    inline_images: bool,
    summary: str,
) -> ToolResultBlocks | str:
    if obs is None:
        return json.dumps(payload, separators=(",", ":"))
    payload["observation"] = str(obs.observation)
    payload["image_width"] = obs.image_width
    payload["image_height"] = obs.image_height
    payload["image_path"] = obs.image_path
    return build_image_tool_result(payload, obs, inline_images=inline_images, summary=summary)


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
    *,
    inline_images: bool,
) -> Callable[..., ToolResultBlocks | str]:
    def desktop_observe(
        scope: Literal["window", "display"] = "window",
        display_id: int | None = None,
        max_dimension: int | None = None,
    ) -> ToolResultBlocks | str:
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
            return _json_error(exc.code, exc.detail, session=session)
        last_obs.clear()
        last_obs[obs.observation] = obs
        return build_image_tool_result(
            observation_meta(obs, scope=scope),
            obs,
            inline_images=inline_images,
            summary=f"Captured desktop {scope} ({obs.image_width}x{obs.image_height})",
        )

    return desktop_observe


def _make_inspect(
    session: DesktopVisionSession,
    gate: object | None,
    last_obs: dict[UUID, DesktopVisionObservation],
    *,
    inline_images: bool,
) -> Callable[..., ToolResultBlocks | str]:
    def desktop_inspect(
        x: float,
        y: float,
        width: float,
        height: float,
        observation: str | None = None,
    ) -> ToolResultBlocks | str:
        tier = _tier_blocked(gate)
        if tier is not None:
            return _json_error("permission.denied", f"Desktop tools are disabled in '{tier}' tier.")
        obs_id: UUID | None = None
        if observation is not None:
            try:
                obs_id = UUID(observation)
            except ValueError:
                return _json_error("desktop.invalid_request", "observation must be a valid UUID.")
        try:
            obs = inspect_desktop_region(
                session,
                DesktopInspectRegionRequest(
                    x=float(x),
                    y=float(y),
                    width=float(width),
                    height=float(height),
                    observation=obs_id,
                ),
            )
        except DesktopVisionError as exc:
            return _json_error(exc.code, exc.detail)
        last_obs.clear()
        last_obs[obs.observation] = obs
        return build_image_tool_result(
            observation_meta(obs, scope="inspect"),
            obs,
            inline_images=inline_images,
            summary=f"Inspected Retina region ({obs.image_width}x{obs.image_height})",
        )

    return desktop_inspect


def _dispatch_switch(
    session: DesktopVisionSession,
    args: dict[str, object],
    last_obs: dict[UUID, DesktopVisionObservation],
    *,
    inline_images: bool,
    auto_observe: bool,
) -> ToolResultBlocks | str:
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
    payload: dict[str, object] = {"ok": True, **receipt_meta(receipt)}
    post = (
        _auto_capture(
            session,
            last_obs=last_obs,
            scope="window",
            settle_ms=recommend_settle_ms("switch_window"),
        )
        if auto_observe
        else None
    )
    return _attach_post_frame(
        payload, post, inline_images=inline_images, summary=f"Switched to {match.owner}"
    )


def _dispatch_launch(
    session: DesktopVisionSession,
    args: dict[str, object],
    last_obs: dict[UUID, DesktopVisionObservation],
    *,
    inline_images: bool,
    auto_observe: bool,
) -> ToolResultBlocks | str:
    app = args.get("app")
    if not isinstance(app, str) or not app.strip():
        return _json_error("desktop.invalid_request", "launch_app requires a non-empty app name.")
    try:
        win, receipt = launch_desktop_app(
            session,
            app=app,
            reason=str(args.get("reason") or f"Launch {app}"),
        )
    except DesktopVisionError as exc:
        return _json_error(exc.code, exc.detail, receipt=_latest_receipt(session))
    payload: dict[str, object] = {"ok": True, **receipt_meta(receipt), "window": win.model_dump()}
    # BB-361: allow macOS open/resize animations to settle before first capture.
    post = (
        _auto_capture(session, last_obs=last_obs, scope="window", settle_ms=350)
        if auto_observe
        else None
    )
    return _attach_post_frame(
        payload, post, inline_images=inline_images, summary=f"Launched {win.owner}"
    )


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
    obs = last_obs.get(obs_id)
    if obs is None:
        return None, _json_error(
            "desktop.stale_observation",
            "Observation token is stale or unknown. Call desktop_observe again.",
        )
    return obs, None


def _dispatch_single_action(
    session: DesktopVisionSession,
    action: str,
    obs: DesktopVisionObservation,
    kwargs: dict[str, object],
) -> DesktopActionReceipt:
    if action == "symbolic_hotkey":
        name = kwargs.get("name")
        if not isinstance(name, str) or not name.strip():
            raise DesktopVisionError(
                "symbolic_hotkey requires a non-empty shortcut name.",
                code="desktop.invalid_request",
            )
        return run_symbolic_hotkey(
            session,
            observation=obs.observation,
            name=name,
            reason=str(kwargs.get("reason") or f"Symbolic hotkey {name}"),
        )
    sx = kwargs.get("x")
    sy = kwargs.get("y")
    if action == "scroll":
        sx = obs.image_width / 2.0 if sx is None else sx
        sy = obs.image_height / 2.0 if sy is None else sy
    proposal = DesktopStepProposal.model_validate(
        {
            "action": action,
            "x": sx,
            "y": sy,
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
    return session.execute_step(
        obs,
        proposal,
        verify_visual_change=bool(kwargs.get("verify_visual_change", False)),
    )


def _dispatch_wait(
    session: DesktopVisionSession,
    kwargs: dict[str, object],
    last_obs: dict[UUID, DesktopVisionObservation],
    *,
    inline_images: bool,
    auto_observe: bool,
) -> ToolResultBlocks | str:
    raw_timeout = kwargs.get("timeout_ms")
    timeout_ms = raw_timeout if isinstance(raw_timeout, int) else 500
    try:
        res = wait_for_desktop_settle(session, timeout_ms=timeout_ms)
    except DesktopVisionError as exc:
        return _json_error(exc.code, exc.detail)
    payload: dict[str, object] = {
        "ok": True,
        "changed": res.changed,
        "elapsed_ms": round(res.elapsed_ms, 2),
    }
    scope: Literal["window", "display"] = (
        "display" if session._target.kind == "desktop_display" else "window"
    )
    post = (
        _auto_capture(session, last_obs=last_obs, scope=scope, settle_ms=0)
        if auto_observe
        else None
    )
    return _attach_post_frame(
        payload, post, inline_images=inline_images, summary="Waited for desktop repaint"
    )


def _dispatch_batch(
    session: DesktopVisionSession,
    kwargs: dict[str, object],
    last_obs: dict[UUID, DesktopVisionObservation],
    *,
    inline_images: bool,
    auto_observe: bool,
) -> ToolResultBlocks | str:
    obs, obs_error = _resolve_observation(kwargs, last_obs)
    if obs_error is not None or obs is None:
        return obs_error or _json_error("desktop.stale_observation", "Missing observation.")
    confirmed = bool(kwargs.get("confirmed", False))
    try:
        steps = parse_batch_steps(kwargs.get("actions"))
        for step in steps:
            require_risky_confirmation(
                session,
                operation=step.action,
                reason=step.reason,
                combo=step.combo,
                confirmed=confirmed,
            )
        last_obs.pop(obs.observation, None)
        result = run_desktop_action_batch(
            session,
            observation=obs,
            steps=steps,
            options=DesktopBatchOptions(
                auto_observe=auto_observe,
                settle_ms=recommend_settle_ms(steps[-1].action),
            ),
        )
    except DesktopVisionError as exc:
        return _json_error(exc.code, exc.detail, receipt=_latest_receipt(session), session=session)
    return format_batch_result(result, last_obs=last_obs, inline_images=inline_images)


def _dispatch_observed_action(
    session: DesktopVisionSession,
    kwargs: dict[str, object],
    last_obs: dict[UUID, DesktopVisionObservation],
    *,
    inline_images: bool,
    auto_observe: bool,
) -> ToolResultBlocks | str:
    action = str(kwargs.get("action") or "")
    obs, obs_error = _resolve_observation(kwargs, last_obs)
    if obs_error is not None or obs is None:
        return obs_error or _json_error("desktop.stale_observation", "Missing observation.")
    confirmed = bool(kwargs.get("confirmed", False))
    try:
        raw_combo = kwargs.get("combo")
        require_risky_confirmation(
            session,
            operation=action,
            reason=str(kwargs.get("reason") or ""),
            combo=raw_combo if isinstance(raw_combo, str) else None,
            confirmed=confirmed,
        )
        receipt = _dispatch_single_action(session, action, obs, kwargs)
    except DesktopVisionError as exc:
        if exc.code not in {"desktop.invalid_proposal", "desktop.confirmation_required"}:
            last_obs.pop(obs.observation, None)
        return _json_error(exc.code, exc.detail, receipt=_latest_receipt(session), session=session)
    except ValueError as exc:
        return _json_error("desktop.invalid_proposal", str(exc))
    last_obs.pop(obs.observation, None)
    payload: dict[str, object] = {"ok": True, **receipt_meta(receipt)}
    scope: Literal["window", "display"] = (
        "display" if session._target.kind == "desktop_display" else "window"
    )
    post = (
        _auto_capture(
            session,
            last_obs=last_obs,
            scope=scope,
            settle_ms=recommend_settle_ms(action),
        )
        if auto_observe
        else None
    )
    return _attach_post_frame(
        payload, post, inline_images=inline_images, summary=f"Executed desktop {action}"
    )


def _make_act(
    session: DesktopVisionSession,
    gate: object | None,
    last_obs: dict[UUID, DesktopVisionObservation],
    *,
    inline_images: bool,
) -> Callable[..., ToolResultBlocks | str]:
    unobserved_handlers = {
        "switch_window": _dispatch_switch,
        "launch_app": _dispatch_launch,
        "wait": _dispatch_wait,
    }

    def desktop_act(**kwargs: object) -> ToolResultBlocks | str:
        tier = _tier_blocked(gate)
        if tier is not None:
            return _json_error("permission.denied", f"Desktop tools are disabled in '{tier}' tier.")
        auto_obs = bool(kwargs.get("auto_observe", inline_images))
        if kwargs.get("actions") is not None:
            return _dispatch_batch(
                session, kwargs, last_obs, inline_images=inline_images, auto_observe=auto_obs
            )
        action = str(kwargs.get("action") or "")
        handler = unobserved_handlers.get(action)
        if handler is not None:
            return handler(
                session, kwargs, last_obs, inline_images=inline_images, auto_observe=auto_obs
            )
        return _dispatch_observed_action(
            session, kwargs, last_obs, inline_images=inline_images, auto_observe=auto_obs
        )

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
    inline_images: bool = False,
) -> None:
    """Register opt-in macOS desktop vision tools onto *registry*."""
    last_obs: dict[UUID, DesktopVisionObservation] = {}
    registry.register(DESKTOP_LIST_WINDOWS_SCHEMA, _make_list_windows(session, gate))
    registry.register(
        DESKTOP_OBSERVE_SCHEMA,
        _make_observe(session, gate, last_obs, inline_images=inline_images),
    )
    registry.register(
        DESKTOP_INSPECT_SCHEMA,
        _make_inspect(session, gate, last_obs, inline_images=inline_images),
    )
    registry.register(
        DESKTOP_ACT_SCHEMA,
        _make_act(session, gate, last_obs, inline_images=inline_images),
    )
    registry.register(DESKTOP_STOP_SCHEMA, _make_stop(session, gate))
