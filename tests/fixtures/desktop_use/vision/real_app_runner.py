"""Run live multi-step vision-only trials on real macOS apps (zero AX tree)."""

from __future__ import annotations

import argparse
import base64
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
from PIL import Image
from vision_protocol import (
    VisionObservation,
    VisionPipeClient,
    VisionProtocolError,
    VisionStepProposal,
    WindowSummary,
    parse_step_proposal,
)
from vision_runner import ProviderEndpoint, _load_provider_endpoint


@dataclass(frozen=True, slots=True)
class StepRecord:
    """Measured telemetry for one step in a multi-step vision-only task."""

    step: int
    action: str
    capture_ms: float
    encode_ms: float
    image_kb: float
    proposal_ms: float
    dispatch_ms: float
    detail: str


def _launch_app(
    peer: str,
    *,
    app_path: str,
    file_path: Path | None = None,
) -> tuple[int, int]:
    cmd = [peer, "--launch-app", "--app-path", app_path]
    if file_path is not None:
        cmd.extend(["--file", str(file_path)])
    proc = subprocess.run(  # noqa: S603 - Invokes the local compiled Swift fixture binary.
        cmd,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=True,
    )
    payload = json.loads(proc.stdout.strip())
    return int(payload["pid"]), int(payload["window_id"])


def _terminate_pid(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return


def _list_windows_cli(peer: str, *, owner_contains: str) -> list[WindowSummary]:
    proc = subprocess.run(  # noqa: S603 - Invokes the local compiled Swift fixture binary.
        [peer, "--list-windows", "--owner", owner_contains],
        capture_output=True,
        text=True,
        timeout=10.0,
        check=True,
    )
    payload = json.loads(proc.stdout.strip())
    return [WindowSummary.model_validate(item) for item in payload.get("windows", [])]


def _with_reasoning(endpoint: ProviderEndpoint, effort: Literal["none", "low"]) -> ProviderEndpoint:
    if effort == "low":
        return ProviderEndpoint(
            provider=endpoint.provider,
            model=endpoint.model,
            base_url=endpoint.base_url,
            api_key=endpoint.api_key,
            extra_body={"reasoning_effort": "low"},
        )
    if endpoint.provider == "sarvam":
        extra: dict[str, object] = {"chat_template_kwargs": {"thinking": False}}
    else:
        extra = {"reasoning_effort": "none"}
    return ProviderEndpoint(
        provider=endpoint.provider,
        model=endpoint.model,
        base_url=endpoint.base_url,
        api_key=endpoint.api_key,
        extra_body=extra,
    )


def _patch_mad(
    img_a_path: str,
    img_b_path: str,
    *,
    center_x: float,
    center_y: float,
    radius: int = 24,
) -> float:
    im_a = Image.open(img_a_path).convert("RGB")
    im_b = Image.open(img_b_path).convert("RGB")
    w, h = im_a.size
    x0 = max(0, int(center_x) - radius)
    y0 = max(0, int(center_y) - radius)
    x1 = min(w, int(center_x) + radius)
    y1 = min(h, int(center_y) + radius)
    bytes_a = im_a.crop((x0, y0, x1, y1)).tobytes()
    bytes_b = im_b.crop((x0, y0, x1, y1)).tobytes()
    if not bytes_a or len(bytes_a) != len(bytes_b):
        return 0.0
    total = sum(abs(a - b) for a, b in zip(bytes_a, bytes_b, strict=True))
    return total / (len(bytes_a) * 255.0)


def _request_step_proposal(
    http_client: httpx.Client,
    endpoint: ProviderEndpoint,
    observation: VisionObservation,
    *,
    goal: str,
    allowed_actions: tuple[str, ...],
    history: list[str],
) -> tuple[VisionStepProposal, float]:
    image_bytes = Path(observation.image_path).read_bytes()
    b64_img = base64.b64encode(image_bytes).decode("ascii")
    mime = "image/jpeg" if observation.image_format == "jpeg" else "image/png"
    history_block = "\n".join(f"- {item}" for item in history) if history else "(none yet)"
    actions_str = ", ".join(allowed_actions)
    w = observation.image_width
    h = observation.image_height
    prompt = (
        "You are operating a visible macOS app window from pixels only (no Accessibility tree). "
        f"The image is {w}x{h} pixels with origin (0, 0) at top-left.\n"
        f"Goal: {goal}\n"
        f"Allowed actions: {actions_str}\n"
        f"Completed steps so far:\n{history_block}\n"
        "Return ONLY the single next action as one JSON object with keys:\n"
        '{"action":string,"x":number|null,"y":number|null,"text":string|null,'
        '"combo":string|null,"candidates":integer,"answer":string,"reason":string}\n'
        "Rules: for click/double_click/right_click set exact pixel center (x, y) and candidates=1. "
        "For type_text set text. For hotkey set combo (e.g. 'cmd+a', 'cmd+s', 'return'). "
        "When the goal is fully achieved on screen, return action='done' with answer set."
    )
    body: dict[str, object] = {
        "model": endpoint.model,
        "temperature": 0.0,
        "max_tokens": 512,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64_img}"}},
                ],
            }
        ],
    }
    body.update(endpoint.extra_body)

    started = time.perf_counter()
    resp = http_client.post(
        f"{endpoint.base_url}/chat/completions",
        json=body,
        headers={
            "Authorization": f"Bearer {endpoint.api_key}",
            "Content-Type": "application/json",
        },
    )
    if resp.status_code >= 400:
        raise VisionProtocolError(
            f"Vision provider returned HTTP {resp.status_code}: {resp.text[:300]}",
            code="vision.provider_http_error",
        )
    proposal_ms = (time.perf_counter() - started) * 1000.0
    content = resp.json()["choices"][0]["message"].get("content") or ""
    proposal = parse_step_proposal(content, image_width=w, image_height=h)
    return proposal, proposal_ms


def _dispatch_step(
    client: VisionPipeClient,
    obs: VisionObservation,
    proposal: VisionStepProposal,
) -> tuple[float, str]:
    if proposal.action == "click":
        assert proposal.x is not None and proposal.y is not None
        res = client.click(
            observation=obs.observation,
            x=proposal.x,
            y=proposal.y,
            button="left",
            candidates=proposal.candidates,
            verify_visual_change=False,
        )
        return res.dispatch_verify_ms, f"click({proposal.x:.0f},{proposal.y:.0f})"
    if proposal.action == "double_click":
        assert proposal.x is not None and proposal.y is not None
        res = client.click(
            observation=obs.observation,
            x=proposal.x,
            y=proposal.y,
            button="double",
            candidates=proposal.candidates,
            verify_visual_change=False,
        )
        return res.dispatch_verify_ms, f"double_click({proposal.x:.0f},{proposal.y:.0f})"
    if proposal.action == "right_click":
        assert proposal.x is not None and proposal.y is not None
        res = client.click(
            observation=obs.observation,
            x=proposal.x,
            y=proposal.y,
            button="right",
            candidates=proposal.candidates,
            verify_visual_change=False,
        )
        return res.dispatch_verify_ms, f"right_click({proposal.x:.0f},{proposal.y:.0f})"
    if proposal.action == "type_text":
        assert proposal.text is not None
        res = client.type_text(observation=obs.observation, text=proposal.text)
        return res.dispatch_verify_ms, f"type_text({proposal.text!r})"
    if proposal.action == "paste_text":
        assert proposal.text is not None
        res = client.paste_text(observation=obs.observation, text=proposal.text)
        return res.dispatch_verify_ms, f"paste_text({proposal.text!r})"
    if proposal.action == "hotkey":
        assert proposal.combo is not None
        res = client.hotkey(observation=obs.observation, combo=proposal.combo)
        return res.dispatch_verify_ms, f"hotkey({proposal.combo!r})"
    raise VisionProtocolError(f"Unsupported step action: {proposal.action}")


def _run_textedit_trial(
    peer: str,
    scratch_dir: Path,
    http_client: httpx.Client,
    endpoint: ProviderEndpoint,
    *,
    image_format: Literal["png", "jpeg"],
    capture_scale: float,
    overlay: bool,
) -> list[StepRecord]:
    # Includes non-dictionary proper noun "Hachi" to verify paste_text defeats macOS autocorrect.
    expected_text = "Hachi vision handoff 2026"
    draft_path = scratch_dir / "vision_handoff.txt"
    draft_path.write_text("Initial placeholder\n", encoding="utf-8")

    pid, wid = _launch_app(
        peer,
        app_path="/System/Applications/TextEdit.app",
        file_path=draft_path,
    )
    time.sleep(0.35)
    try:
        cmd = [
            peer,
            "--pipe",
            "--scratch-dir",
            str(scratch_dir),
            "--target-pid",
            str(pid),
            "--target-window-id",
            str(wid),
        ]
        if overlay:
            cmd.append("--overlay")
        records: list[StepRecord] = []
        history: list[str] = []
        goal = (
            f"Click inside the document editor, select all with hotkey 'cmd+a', "
            f"insert the exact text '{expected_text}' using action='paste_text', "
            "save with hotkey 'cmd+s', and then return action='done'."
        )
        allowed = ("click", "hotkey", "paste_text", "done", "refuse")
        with VisionPipeClient(cmd, timeout=30.0) as client:
            for step in range(1, 8):
                obs = client.observe(
                    mode="warm_stream",
                    capture_scale=capture_scale,
                    image_format=image_format,
                )
                proposal, prop_ms = _request_step_proposal(
                    http_client,
                    endpoint,
                    obs,
                    goal=goal,
                    allowed_actions=allowed,
                    history=history,
                )
                if proposal.action == "done":
                    records.append(
                        StepRecord(
                            step=step,
                            action="done",
                            capture_ms=obs.capture_ms,
                            encode_ms=obs.encode_ms,
                            image_kb=obs.image_bytes / 1024.0,
                            proposal_ms=prop_ms,
                            dispatch_ms=0.0,
                            detail=proposal.reason,
                        )
                    )
                    break
                if proposal.action == "refuse":
                    raise VisionProtocolError(f"Model refused TextEdit step: {proposal.reason}")
                try:
                    disp_ms, summary = _dispatch_step(client, obs, proposal)
                except VisionProtocolError as exc:
                    if exc.code in {"vision.stale_observation", "vision.target_moved"}:
                        history.append(f"Step {step}: refused ({exc.code}); re-observing")
                        time.sleep(0.15)
                        continue
                    raise
                history.append(f"Step {step}: {summary} ({proposal.reason})")
                records.append(
                    StepRecord(
                        step=step,
                        action=proposal.action,
                        capture_ms=obs.capture_ms,
                        encode_ms=obs.encode_ms,
                        image_kb=obs.image_bytes / 1024.0,
                        proposal_ms=prop_ms,
                        dispatch_ms=disp_ms,
                        detail=summary,
                    )
                )
                time.sleep(0.18)

        # Wait briefly for macOS file flush, then independently verify saved bytes on disk.
        saved = ""
        for _ in range(10):
            saved = draft_path.read_text(encoding="utf-8").strip()
            if saved == expected_text:
                break
            time.sleep(0.15)
        if saved != expected_text:
            raise VisionProtocolError(
                f"TextEdit independent file readback mismatch: expected {expected_text!r}, "
                f"got {saved!r}",
                code="vision.readback_mismatch",
            )
        return records
    finally:
        _terminate_pid(pid)


def _run_calculator_trial(
    peer: str,
    scratch_dir: Path,
    http_client: httpx.Client,
    endpoint: ProviderEndpoint,
    *,
    image_format: Literal["png", "jpeg"],
    capture_scale: float,
    overlay: bool,
) -> tuple[list[StepRecord], str]:
    pid, wid = _launch_app(
        peer,
        app_path="/System/Applications/Calculator.app",
    )
    time.sleep(0.35)
    try:
        cmd = [
            peer,
            "--pipe",
            "--scratch-dir",
            str(scratch_dir),
            "--target-pid",
            str(pid),
            "--target-window-id",
            str(wid),
        ]
        if overlay:
            cmd.append("--overlay")
        records: list[StepRecord] = []
        history: list[str] = []
        goal = (
            "Use ONLY pixel clicks on the calculator buttons to compute 27 * 14. "
            "If the display is not empty/0 at the start, click AC/C first. "
            "Then click 2, 7, multiplication (x), 1, 4, and equals (=). "
            "Once the display shows the computed result, return action='done' "
            "with 'answer' set to the exact integer shown on the display."
        )
        allowed = ("click", "done", "refuse")
        final_answer = ""
        with VisionPipeClient(cmd, timeout=30.0) as client:
            for step in range(1, 16):
                obs = client.observe(
                    mode="warm_stream",
                    capture_scale=capture_scale,
                    image_format=image_format,
                )
                proposal, prop_ms = _request_step_proposal(
                    http_client,
                    endpoint,
                    obs,
                    goal=goal,
                    allowed_actions=allowed,
                    history=history,
                )
                if proposal.action == "done":
                    final_answer = proposal.answer.strip().replace(",", "")
                    records.append(
                        StepRecord(
                            step=step,
                            action="done",
                            capture_ms=obs.capture_ms,
                            encode_ms=obs.encode_ms,
                            image_kb=obs.image_bytes / 1024.0,
                            proposal_ms=prop_ms,
                            dispatch_ms=0.0,
                            detail=f"answer={final_answer}",
                        )
                    )
                    break
                if proposal.action == "refuse":
                    raise VisionProtocolError(f"Model refused Calculator step: {proposal.reason}")
                try:
                    disp_ms, summary = _dispatch_step(client, obs, proposal)
                except VisionProtocolError as exc:
                    if exc.code in {"vision.stale_observation", "vision.target_moved"}:
                        sys.stdout.write(
                            f"  [calc step {step}] refused {exc.code} for {proposal.action} "
                            f"({proposal.x},{proposal.y}); re-observing\n"
                        )
                        history.append(f"Step {step}: refused ({exc.code}); re-observing")
                        time.sleep(0.15)
                        continue
                    raise
                sys.stdout.write(f"  [calc step {step}] {summary} ({proposal.reason})\n")
                history.append(f"Step {step}: {summary} ({proposal.reason})")
                records.append(
                    StepRecord(
                        step=step,
                        action=proposal.action,
                        capture_ms=obs.capture_ms,
                        encode_ms=obs.encode_ms,
                        image_kb=obs.image_bytes / 1024.0,
                        proposal_ms=prop_ms,
                        dispatch_ms=disp_ms,
                        detail=summary,
                    )
                )
                time.sleep(0.14)

            # Independent readback via Cmd+C -> pbpaste without giving AX to the model.
            obs_copy = client.observe(
                mode="warm_stream",
                capture_scale=capture_scale,
                image_format=image_format,
            )
            client.hotkey(observation=obs_copy.observation, combo="cmd+c")
            time.sleep(0.1)
            clip = (
                subprocess.run(  # noqa: S603 - Fixed macOS pbpaste binary.
                    ["/usr/bin/pbpaste"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=True,
                )
                .stdout.strip()
                .replace(",", "")
            )

        if final_answer != "378" or clip != "378":
            raise VisionProtocolError(
                f"Calculator verification mismatch: model={final_answer!r}, clipboard={clip!r}",
                code="vision.readback_mismatch",
            )
        return records, clip
    finally:
        _terminate_pid(pid)


def _run_spotify_trial(
    peer: str,
    scratch_dir: Path,
    http_client: httpx.Client,
    endpoint: ProviderEndpoint,
    *,
    image_format: Literal["png", "jpeg"],
    max_dimension: int,
    overlay: bool,
) -> list[StepRecord]:
    windows = _list_windows_cli(peer, owner_contains="Spotify")
    if not windows:
        raise VisionProtocolError("No visible Spotify window found on screen.")
    target = max(windows, key=lambda w: w.bounds.width * w.bounds.height)
    cmd = [
        peer,
        "--pipe",
        "--scratch-dir",
        str(scratch_dir),
        "--target-pid",
        str(target.pid),
        "--target-window-id",
        str(target.window_id),
    ]
    if overlay:
        cmd.append("--overlay")

    records: list[StepRecord] = []
    # Adaptive: start fast (thinking=off), escalate to low if first click misses visually.
    with VisionPipeClient(cmd, timeout=30.0) as client:
        client.switch_window(pid=target.pid, window_id=target.window_id)
        time.sleep(0.25)

        toggled = False
        click_xy: tuple[float, float] | None = None
        for step, effort in enumerate(("none", "low"), start=1):
            active_ep = _with_reasoning(endpoint, effort)
            obs_before = client.observe(
                mode="warm_stream",
                capture_scale=1.5,
                image_format=image_format,
                max_dimension=max_dimension,
            )
            goal = (
                "Locate the main circular Play/Pause button in the bottom-center playback bar "
                "of Spotify and click its exact center to toggle playback. "
                "Mention the visible track title in 'reason'."
            )
            proposal, prop_ms = _request_step_proposal(
                http_client,
                active_ep,
                obs_before,
                goal=goal,
                allowed_actions=("click", "refuse"),
                history=[],
            )
            if proposal.action != "click" or proposal.x is None or proposal.y is None:
                raise VisionProtocolError(f"Model refused Spotify Play/Pause: {proposal.reason}")
            disp_ms, summary = _dispatch_step(client, obs_before, proposal)
            time.sleep(0.35)
            obs_after = client.observe(
                mode="warm_stream",
                capture_scale=1.5,
                image_format=image_format,
                max_dimension=max_dimension,
            )
            icon_diff = _patch_mad(
                obs_before.image_path,
                obs_after.image_path,
                center_x=proposal.x,
                center_y=proposal.y,
                radius=24,
            )
            records.append(
                StepRecord(
                    step=step,
                    action=f"click(effort={effort})",
                    capture_ms=obs_before.capture_ms,
                    encode_ms=obs_before.encode_ms,
                    image_kb=obs_before.image_bytes / 1024.0,
                    proposal_ms=prop_ms,
                    dispatch_ms=disp_ms,
                    detail=f"{summary} icon_diff={icon_diff:.4f} ({proposal.reason})",
                )
            )
            if icon_diff > 0.015:
                toggled = True
                click_xy = (proposal.x, proposal.y)
                break

        if not toggled or click_xy is None:
            raise VisionProtocolError(
                "Spotify Play/Pause icon did not visibly change after click.",
                code="vision.unverified",
            )

        # Toggle back once to restore the user's original Spotify playback state cleanly.
        obs_restore = client.observe(
            mode="warm_stream",
            capture_scale=1.5,
            image_format=image_format,
            max_dimension=max_dimension,
        )
        res_restore = client.click(
            observation=obs_restore.observation,
            x=click_xy[0],
            y=click_xy[1],
            button="left",
            candidates=1,
            verify_visual_change=False,
        )
        records.append(
            StepRecord(
                step=len(records) + 1,
                action="restore_toggle",
                capture_ms=obs_restore.capture_ms,
                encode_ms=obs_restore.encode_ms,
                image_kb=obs_restore.image_bytes / 1024.0,
                proposal_ms=0.0,
                dispatch_ms=res_restore.dispatch_verify_ms,
                detail=f"click({click_xy[0]:.0f},{click_xy[1]:.0f}) restored playback state",
            )
        )
    return records


def _run_godot_trial(
    peer: str,
    scratch_dir: Path,
    http_client: httpx.Client,
    endpoint: ProviderEndpoint,
    *,
    image_format: Literal["png", "jpeg"],
    max_dimension: int,
    overlay: bool,
) -> tuple[list[StepRecord], WindowSummary]:
    windows = _list_windows_cli(peer, owner_contains="Godot")
    editor = next(
        (w for w in windows if "Godot Engine" in w.title or "main.tscn" in w.title),
        None,
    )
    if editor is None:
        raise VisionProtocolError("No visible Godot Engine editor window found on screen.")

    existing_wids = {w.window_id for w in windows}
    cmd = [
        peer,
        "--pipe",
        "--scratch-dir",
        str(scratch_dir),
        "--target-pid",
        str(editor.pid),
        "--target-window-id",
        str(editor.window_id),
    ]
    if overlay:
        cmd.append("--overlay")

    records: list[StepRecord] = []
    spawned: WindowSummary | None = None
    with VisionPipeClient(cmd, timeout=30.0) as client:
        client.switch_window(pid=editor.pid, window_id=editor.window_id)
        time.sleep(0.30)

        # Adaptive: try fast thinking=off first, escalate to low if no game window spawns.
        for step, effort in enumerate(("none", "low"), start=1):
            active_ep = _with_reasoning(endpoint, effort)
            obs = client.observe(
                mode="warm_stream",
                capture_scale=1.5,
                image_format=image_format,
                max_dimension=max_dimension,
            )
            goal = (
                "Locate the Run Project Play icon (triangle ▶ button in the top-right toolbar "
                "of the Godot Engine editor, next to Pause/Stop/Run Current Scene) and click its "
                "exact pixel center to launch the game."
            )
            proposal, prop_ms = _request_step_proposal(
                http_client,
                active_ep,
                obs,
                goal=goal,
                allowed_actions=("click", "refuse"),
                history=[],
            )
            if proposal.action != "click" or proposal.x is None or proposal.y is None:
                raise VisionProtocolError(f"Model refused Godot Play click: {proposal.reason}")
            disp_ms, summary = _dispatch_step(client, obs, proposal)
            records.append(
                StepRecord(
                    step=step,
                    action=f"click(effort={effort})",
                    capture_ms=obs.capture_ms,
                    encode_ms=obs.encode_ms,
                    image_kb=obs.image_bytes / 1024.0,
                    proposal_ms=prop_ms,
                    dispatch_ms=disp_ms,
                    detail=f"{summary} ({proposal.reason})",
                )
            )

            # Wait up to 8s for a distinct foreground Godot game window to spawn.
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                now_wins = client.list_windows(owner_contains="Godot")
                fresh = [w for w in now_wins if w.window_id not in existing_wids]
                if fresh:
                    spawned = fresh[0]
                    break
                time.sleep(0.35)
            if spawned is not None:
                break

        if spawned is None:
            raise VisionProtocolError(
                "No distinct Godot game window appeared after clicking Run Project.",
                code="vision.unverified",
            )

        # Independent durability checks at T+5s and T+15s (per checkpoints.md).
        for wait_s, label in ((5.0, "T+5s"), (10.0, "T+15s")):
            time.sleep(wait_s)
            live_wins = client.list_windows(owner_contains="Godot")
            live_ids = {w.window_id for w in live_wins}
            if editor.window_id not in live_ids or spawned.window_id not in live_ids:
                raise VisionProtocolError(
                    f"Godot windows did not stay alive at {label}: live={sorted(live_ids)}",
                    code="vision.unverified",
                )
            sys.stdout.write(
                f"  [godot {label}] verified distinct editor(wid={editor.window_id}) and "
                f"game(wid={spawned.window_id}, title={spawned.title!r}, "
                f"{int(spawned.bounds.width)}x{int(spawned.bounds.height)}) alive.\n"
            )
    return records, spawned


def _print_records(label: str, records: list[StepRecord]) -> None:
    sys.stdout.write(f"=== {label} ({len(records)} steps) ===\n")
    for rec in records:
        sys.stdout.write(
            f"  step {rec.step}: {rec.action} {rec.detail} | "
            f"cap={rec.capture_ms:.2f}ms enc={rec.encode_ms:.2f}ms ({rec.image_kb:.1f}KB) "
            f"prop={rec.proposal_ms:.1f}ms disp={rec.dispatch_ms:.2f}ms\n"
        )


def main() -> None:
    """Run live multi-step vision-only trials against ordinary macOS apps."""
    parser = argparse.ArgumentParser(description="Live multi-step vision trials on macOS apps.")
    parser.add_argument("--peer", required=True)
    parser.add_argument("--scratch-dir", required=True)
    parser.add_argument("--provider", default="sarvam", choices=("sarvam", "siemens"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--image-format", default="jpeg", choices=("png", "jpeg"))
    parser.add_argument("--capture-scale", type=float, default=1.0)
    parser.add_argument("--max-dimension", type=int, default=1280)
    parser.add_argument("--overlay", action="store_true", help="Show focus-safe visual HUD.")
    parser.add_argument(
        "--reasoning",
        default="none",
        choices=("none", "low"),
        help="Default reasoning effort for dense visual grounding.",
    )
    parser.add_argument(
        "--apps",
        default="textedit,calculator",
        help="Comma-separated subset of: textedit,calculator,spotify,godot",
    )
    args = parser.parse_args()

    endpoint = _with_reasoning(_load_provider_endpoint(args.provider, args.model), args.reasoning)
    scratch = Path(args.scratch_dir)
    selected = {a.strip().lower() for a in args.apps.split(",") if a.strip()}
    sys.stdout.write(
        f"Real-app vision trials: provider={endpoint.provider}, model={endpoint.model}, "
        f"format={args.image_format}@{args.capture_scale:.1f}x, max_dim={args.max_dimension}, "
        f"overlay={args.overlay}, apps={sorted(selected)}\n"
    )
    with httpx.Client(timeout=30.0) as http_client:
        if "textedit" in selected:
            te_records = _run_textedit_trial(
                args.peer,
                scratch,
                http_client,
                endpoint,
                image_format=args.image_format,
                capture_scale=args.capture_scale,
                overlay=args.overlay,
            )
            _print_records("TextEdit (verified exact 'Hachi' bytes on disk)", te_records)
        if "calculator" in selected:
            calc_records, clip = _run_calculator_trial(
                args.peer,
                scratch,
                http_client,
                _with_reasoning(endpoint, "low"),
                image_format=args.image_format,
                capture_scale=args.capture_scale,
                overlay=args.overlay,
            )
            _print_records(f"Calculator (verified 27*14={clip})", calc_records)
        if "spotify" in selected:
            sp_records = _run_spotify_trial(
                args.peer,
                scratch,
                http_client,
                endpoint,
                image_format=args.image_format,
                max_dimension=args.max_dimension,
                overlay=args.overlay,
            )
            _print_records("Spotify (verified visual Play/Pause toggle & restore)", sp_records)
        if "godot" in selected:
            gd_records, game_win = _run_godot_trial(
                args.peer,
                scratch,
                http_client,
                endpoint,
                image_format=args.image_format,
                max_dimension=args.max_dimension,
                overlay=args.overlay,
            )
            _print_records(
                f"Godot DQ HD-2D Demo (game wid={game_win.window_id} left open)",
                gd_records,
            )


if __name__ == "__main__":
    main()
