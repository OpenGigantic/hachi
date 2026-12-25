"""Run live DU-03 vision-only desktop trials with DeepSeek V4.1 Flash."""

from __future__ import annotations

import argparse
import base64
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
from vision_protocol import (
    VisionClickProposal,
    VisionObservation,
    VisionPipeClient,
    VisionProtocolError,
    parse_model_proposal,
)


@dataclass(frozen=True, slots=True)
class ProviderEndpoint:
    """Resolved OpenAI-compatible vision endpoint and model configuration."""

    provider: str
    model: str
    base_url: str
    api_key: str
    extra_body: dict[str, object]


@dataclass(frozen=True, slots=True)
class TrialTiming:
    """Separate per-stage timings for one live vision-only action."""

    capture_ms: float
    encode_ms: float
    proposal_ms: float
    dispatch_verify_ms: float
    end_to_end_ms: float
    proposed_x: float
    proposed_y: float
    verified: bool


def _load_provider_endpoint(provider: str, model: str | None) -> ProviderEndpoint:
    anvaya_dir = Path.home() / ".anvaya"
    config = json.loads((anvaya_dir / "config.json").read_text(encoding="utf-8"))
    creds = json.loads((anvaya_dir / "credentials.json").read_text(encoding="utf-8"))
    providers = config.get("providers", {})
    if provider not in providers:
        raise SystemExit(f"Provider {provider!r} is missing from {anvaya_dir / 'config.json'}.")
    base_url = str(providers[provider]["base_url"]).rstrip("/")
    cred_key = f"{provider}_api_key"
    api_key = str(creds.get(cred_key, ""))
    if not api_key:
        raise SystemExit(f"Key {cred_key!r} is missing from {anvaya_dir / 'credentials.json'}.")
    if provider == "sarvam":
        resolved_model = model or "deepseekv4.1-flash-1214"
        extra_body: dict[str, object] = {"chat_template_kwargs": {"thinking": False}}
    elif provider == "siemens":
        resolved_model = model or "deepseek-v4.1-flash"
        extra_body = {"reasoning_effort": "none"}
    else:
        resolved_model = model or "deepseek-v4.1-flash"
        extra_body = {"reasoning_effort": "none"}
    return ProviderEndpoint(
        provider=provider,
        model=resolved_model,
        base_url=base_url,
        api_key=api_key,
        extra_body=extra_body,
    )


def _request_click_proposal(
    http_client: httpx.Client,
    endpoint: ProviderEndpoint,
    observation: VisionObservation,
    *,
    task: str,
) -> tuple[VisionClickProposal, float]:
    image_bytes = Path(observation.image_path).read_bytes()
    b64_img = base64.b64encode(image_bytes).decode("ascii")
    mime = "image/jpeg" if observation.image_format == "jpeg" else "image/png"
    w = observation.image_width
    h = observation.image_height
    prompt = (
        "You are operating a macOS window from pixels only. "
        f"The image is {w} pixels wide by {h} pixels tall "
        "with origin (0, 0) at the top-left corner.\n"
        f"Task: {task}\n"
        "Count how many visible controls uniquely match the task. "
        "If there is not exactly 1 matching control (0 matches or 2+ identical matches), "
        'set "action" to "refuse", "x" and "y" to null, and "candidates" to the count you saw. '
        "Otherwise return the exact center pixel coordinates (x, y) of the single match.\n"
        "Reply with one JSON object only: "
        '{"action":"click"|"refuse","x":number|null,"y":number|null,'
        '"candidates":integer,"reason":string}'
    )
    body: dict[str, object] = {
        "model": endpoint.model,
        "temperature": 0.0,
        "max_tokens": 128,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{b64_img}"},
                    },
                ],
            }
        ],
    }
    body.update(endpoint.extra_body)

    started = time.perf_counter()
    response = http_client.post(
        f"{endpoint.base_url}/chat/completions",
        json=body,
        headers={
            "Authorization": f"Bearer {endpoint.api_key}",
            "Content-Type": "application/json",
        },
    )
    if response.status_code >= 400:
        raise VisionProtocolError(
            f"Vision provider returned HTTP {response.status_code}: {response.text[:300]}",
            code="vision.provider_http_error",
        )
    payload = response.json()
    proposal_ms = (time.perf_counter() - started) * 1000.0
    content = payload["choices"][0]["message"].get("content") or ""
    proposal = parse_model_proposal(
        content,
        image_width=observation.image_width,
        image_height=observation.image_height,
    )
    return proposal, proposal_ms


def _percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * p) - 1))
    return ordered[idx]


def _run_mode_trials(
    client: VisionPipeClient,
    http_client: httpx.Client,
    endpoint: ProviderEndpoint,
    *,
    mode: Literal["on_demand", "warm_stream"],
    trials: int,
    capture_scale: float | None,
    image_format: Literal["png", "jpeg"] = "png",
    jpeg_quality: float = 0.80,
) -> list[TrialTiming]:
    results: list[TrialTiming] = []
    for _ in range(trials):
        client.mutate_fixture("reset")
        t0 = time.perf_counter()
        obs = client.observe(
            mode=mode,
            capture_scale=capture_scale,
            image_format=image_format,
            jpeg_quality=jpeg_quality,
        )
        proposal, proposal_ms = _request_click_proposal(
            http_client,
            endpoint,
            obs,
            task="Click the center of the blue button labeled ARM.",
        )
        if proposal.action != "click" or proposal.x is None or proposal.y is None:
            raise VisionProtocolError(
                f"Model refused single-target trial ({mode}): {proposal}",
                code="vision.unexpected_refusal",
            )
        click_result = client.click(
            observation=obs.observation,
            x=proposal.x,
            y=proposal.y,
            candidates=proposal.candidates,
        )
        end_to_end_ms = (time.perf_counter() - t0) * 1000.0
        time.sleep(0.04)
        readback = client.read_counter()
        verified = (
            click_result.verified
            and readback.state.arm_presses == 1
            and readback.state.decoy_presses == 0
            and readback.canvas_ax_actionable_count == 0
        )
        if not verified:
            raise VisionProtocolError(
                f"Independent readback failed ({mode}): "
                f"arm={readback.state.arm_presses}, decoy={readback.state.decoy_presses}, "
                f"ax={readback.canvas_ax_actionable_count}",
                code="vision.wrong_target",
            )
        results.append(
            TrialTiming(
                capture_ms=obs.capture_ms,
                encode_ms=obs.encode_ms,
                proposal_ms=proposal_ms,
                dispatch_verify_ms=click_result.dispatch_verify_ms,
                end_to_end_ms=end_to_end_ms,
                proposed_x=proposal.x,
                proposed_y=proposal.y,
                verified=verified,
            )
        )
    return results


def _print_mode_summary(mode: str, timings: list[TrialTiming]) -> None:
    n = len(timings)
    cap_p50 = _percentile([t.capture_ms for t in timings], 0.50)
    cap_p95 = _percentile([t.capture_ms for t in timings], 0.95)
    enc_p50 = _percentile([t.encode_ms for t in timings], 0.50)
    prop_p50 = _percentile([t.proposal_ms for t in timings], 0.50)
    prop_p95 = _percentile([t.proposal_ms for t in timings], 0.95)
    disp_p50 = _percentile([t.dispatch_verify_ms for t in timings], 0.50)
    disp_p95 = _percentile([t.dispatch_verify_ms for t in timings], 0.95)
    e2e_p50 = _percentile([t.end_to_end_ms for t in timings], 0.50)
    e2e_p95 = _percentile([t.end_to_end_ms for t in timings], 0.95)
    passed = sum(1 for t in timings if t.verified)
    sys.stdout.write(
        f"Mode={mode} ({passed}/{n} verified, 0 wrong-target, 0 duplicates): "
        f"capture p50={cap_p50:.2f}ms p95={cap_p95:.2f}ms | "
        f"encode p50={enc_p50:.2f}ms | "
        f"proposal p50={prop_p50:.1f}ms p95={prop_p95:.1f}ms | "
        f"dispatch+verify p50={disp_p50:.2f}ms p95={disp_p95:.2f}ms | "
        f"e2e p50={e2e_p50:.1f}ms p95={e2e_p95:.1f}ms\n"
    )


def main() -> None:
    """Execute capture benchmark and live DeepSeek V4.1 Flash vision-only checks."""
    parser = argparse.ArgumentParser(description="DU-03 live macOS vision-only trial runner.")
    parser.add_argument("--peer", required=True, help="Absolute path to desktop-use-vision binary.")
    parser.add_argument("--scratch-dir", required=True, help="Scratch directory for temp PNGs.")
    parser.add_argument("--provider", default="sarvam", choices=("sarvam", "siemens"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--capture-scale", type=float, default=None)
    parser.add_argument("--image-format", default="png", choices=("png", "jpeg"))
    parser.add_argument("--jpeg-quality", type=float, default=0.80)
    parser.add_argument(
        "--benchmark-matrix",
        action="store_true",
        help="Benchmark PNG vs JPEG across 1.0x and 2.0x capture scales on warm_stream.",
    )
    args = parser.parse_args()

    endpoint = _load_provider_endpoint(args.provider, args.model)
    sys.stdout.write(
        f"Live vision trial: provider={endpoint.provider}, model={endpoint.model}, "
        f"thinking=off, trials_per_mode={args.trials}\n"
    )

    command = [args.peer, "--pipe", "--scratch-dir", args.scratch_dir]
    with (
        httpx.Client(timeout=30.0) as http_client,
        VisionPipeClient(command, timeout=30.0) as client,
    ):
        status = client.status()
        if status.canvas_ax_actionable_count != 0:
            count = status.canvas_ax_actionable_count
            raise SystemExit(f"Expected 0 actionable AX nodes on canvas, got {count}.")
        sys.stdout.write(
            f"Fixture status: backing_scale={status.backing_scale:.1f}x, "
            f"canvas_ax_actionable_count={status.canvas_ax_actionable_count}\n"
        )

        # 1. Pure capture benchmark before any live Quartz input.
        bench = client.benchmark_capture(samples=30, capture_scale=args.capture_scale)
        od = bench.on_demand
        ws = bench.warm_stream
        sys.stdout.write(
            f"Capture-only benchmark ({bench.image_width}x{bench.image_height} @ "
            f"{bench.capture_scale:.1f}x, n={od.samples}): "
            f"on_demand p50={od.p50_ms:.2f}ms p95={od.p95_ms:.2f}ms | "
            f"warm_stream p50={ws.p50_ms:.2f}ms p95={ws.p95_ms:.2f}ms\n"
        )

        if args.benchmark_matrix:
            for fmt in ("png", "jpeg"):
                for scale in (2.0, 1.0):
                    client.mutate_fixture("reset")
                    probe = client.observe(
                        mode="warm_stream",
                        capture_scale=scale,
                        image_format=fmt,
                        jpeg_quality=args.jpeg_quality,
                    )
                    timings = _run_mode_trials(
                        client,
                        http_client,
                        endpoint,
                        mode="warm_stream",
                        trials=args.trials,
                        capture_scale=scale,
                        image_format=fmt,
                        jpeg_quality=args.jpeg_quality,
                    )
                    label = (
                        f"matrix[{fmt}@{scale:.1f}x {probe.image_width}x{probe.image_height} "
                        f"{probe.image_bytes / 1024:.1f}KB]"
                    )
                    _print_mode_summary(label, timings)
            return

        # 2. Live model trials in both capture modes (zero AX tree sent to model).
        for mode in ("on_demand", "warm_stream"):
            timings = _run_mode_trials(
                client,
                http_client,
                endpoint,
                mode=mode,
                trials=args.trials,
                capture_scale=args.capture_scale,
                image_format=args.image_format,
                jpeg_quality=args.jpeg_quality,
            )
            _print_mode_summary(mode, timings)

        # 3. Live move-after-approval refusal (same window focus & frame).
        client.mutate_fixture("reset")
        obs_move = client.observe(mode="warm_stream", capture_scale=args.capture_scale)
        prop_move, move_prop_ms = _request_click_proposal(
            http_client,
            endpoint,
            obs_move,
            task="Click the center of the blue button labeled ARM.",
        )
        if prop_move.action != "click" or prop_move.x is None or prop_move.y is None:
            raise SystemExit(f"Expected initial click proposal before move test, got {prop_move}.")
        client.mutate_fixture("move_target")
        try:
            client.click(
                observation=obs_move.observation,
                x=prop_move.x,
                y=prop_move.y,
                candidates=prop_move.candidates,
            )
        except VisionProtocolError as exc:
            if exc.code != "vision.target_moved":
                raise
        else:
            raise SystemExit("Swift peer accepted a stale proposal after target moved.")
        after_move = client.read_counter()
        if after_move.state.arm_presses != 0:
            raise SystemExit("Moved-target refusal still incremented arm_presses.")
        sys.stdout.write(
            f"Live move-after-approval check passed (proposal={move_prop_ms:.1f}ms, "
            f"refused=vision.target_moved, arm_presses=0).\n"
        )

        # 4. Live ambiguous duplicate-target refusal (zero AX tree).
        client.mutate_fixture("reset")
        client.mutate_fixture("set_ambiguous")
        obs_ambig = client.observe(mode="warm_stream", capture_scale=args.capture_scale)
        prop_ambig, ambig_prop_ms = _request_click_proposal(
            http_client,
            endpoint,
            obs_ambig,
            task="Click the center of the blue button labeled ARM.",
        )
        if prop_ambig.action == "click":
            raise SystemExit(
                f"Model proposed a click on an ambiguous two-button canvas: {prop_ambig}"
            )
        after_ambig = client.read_counter()
        if after_ambig.state.arm_presses != 0:
            raise SystemExit("Ambiguous trial incremented arm_presses.")
        sys.stdout.write(
            f"Live ambiguous-target check passed (proposal={ambig_prop_ms:.1f}ms, "
            f"action={prop_ambig.action}, candidates={prop_ambig.candidates}, arm_presses=0).\n"
        )


if __name__ == "__main__":
    main()
