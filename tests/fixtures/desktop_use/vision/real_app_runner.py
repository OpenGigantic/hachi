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
from vision_protocol import (
    VisionObservation,
    VisionPipeClient,
    VisionProtocolError,
    VisionStepProposal,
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
) -> list[StepRecord]:
    expected_text = "Vision handoff check 2026"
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
        records: list[StepRecord] = []
        history: list[str] = []
        goal = (
            f"Click inside the document editor, select all with hotkey 'cmd+a', "
            f"type the exact text '{expected_text}', save with hotkey 'cmd+s', "
            "and then return action='done'."
        )
        allowed = ("click", "hotkey", "type_text", "done", "refuse")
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
    parser.add_argument(
        "--reasoning",
        default="none",
        choices=("none", "low"),
        help="Reasoning effort for dense visual grounding.",
    )
    parser.add_argument(
        "--apps",
        default="textedit,calculator",
        help="Comma-separated subset of: textedit,calculator",
    )
    args = parser.parse_args()

    endpoint = _load_provider_endpoint(args.provider, args.model)
    if args.reasoning == "low":
        endpoint = ProviderEndpoint(
            provider=endpoint.provider,
            model=endpoint.model,
            base_url=endpoint.base_url,
            api_key=endpoint.api_key,
            extra_body={"reasoning_effort": "low"},
        )
    scratch = Path(args.scratch_dir)
    selected = {a.strip().lower() for a in args.apps.split(",") if a.strip()}
    sys.stdout.write(
        f"Real-app vision trials: provider={endpoint.provider}, model={endpoint.model}, "
        f"format={args.image_format}@{args.capture_scale:.1f}x, apps={sorted(selected)}\n"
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
            )
            _print_records("TextEdit (verified exact bytes on disk)", te_records)
        if "calculator" in selected:
            calc_records, clip = _run_calculator_trial(
                args.peer,
                scratch,
                http_client,
                endpoint,
                image_format=args.image_format,
                capture_scale=args.capture_scale,
            )
            _print_records(f"Calculator (verified 27*14={clip})", calc_records)


if __name__ == "__main__":
    main()
