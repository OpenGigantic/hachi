# macOS vision desktop use research

This document records research, benchmarks, and contract verification for Hachi's native macOS vision desktop capability (checkpoint DU-03).
All trials in this document operate without giving the model an Accessibility tree.

## Architecture and design

The native helper is a session-scoped Swift binary compiled for `arm64-apple-macosx26.0` and driven by Python over newline-delimited JSON pipes.
Keeping the helper protocol bounded and versioned lets the planned Rust core replace the Python caller without rewriting the macOS API layer.

Key design choices verified in DU-03:

- Separate picture-pixel coordinates from Quartz desktop points with an explicit `PictureToDesktopTransform` attached to each observation.
  Display scaling and multi-display origins stay on the local client.
- Compare on-demand `SCScreenshotManager.captureImage` capture against a warm `SCStream` latest-frame buffer before dispatching input.
  `SCStreamConfiguration.queueDepth` must stay at 3 or higher so macOS does not starve the IOSurface pool and freeze the stream after the first frame, while the client retains only the single latest `CGImage` in memory.
- Gate every Quartz click on a one-use observation UUID, window focus and bounds (`DisplayFrameFence`), display scale consistency, `CGWindowListCopyWindowInfo` occlusion checks (excluding macOS's full-screen `Dock` compositing surface at `kCGDockWindowLevel`), and a pre-dispatch pixel-patch check around the proposed coordinate so a target that moves without changing window focus is refused as `target_moved`.
- Keep raw screenshots inside `$ANV_SCRATCH_DIR` and delete them when the runner exits.

## Verification commands

Run from the worktree root in an unlocked Apple silicon macOS desktop session with Screen Recording and Accessibility granted to the runner:

```bash
bash tests/fixtures/desktop_use/vision/run_vision.sh --native-checks
bash tests/fixtures/desktop_use/vision/run_vision.sh --permission-denied
UV_PROJECT_ENVIRONMENT="$PWD/.venv" bash tests/fixtures/desktop_use/vision/run_vision.sh --live-trial --provider sarvam --model deepseekv4.1-flash-1214 --trials 5
UV_PROJECT_ENVIRONMENT="$PWD/.venv" bash tests/fixtures/desktop_use/vision/run_vision.sh --live-trial --provider siemens --model deepseek-v4.1-flash --trials 2
```

## Measured DU-03 results

Environment: Apple silicon Mac, macOS 27.4, Swift 6.4, 2.0x Retina display, visual-only canvas fixture (`480x320` points, `960x704` captured window pixels, `0` actionable Accessibility nodes on the canvas).

### Capture-only comparison (n=30 after 5 warm-ups)

| Capture mode | Capture p50 (ms) | Capture p95 (ms) | PNG encode p50 (ms) |
|:--|--:|--:|--:|
| `on_demand` (`SCScreenshotManager`) | 15.96 | 18.68 | 5.68 |
| `warm_stream` (`SCStream`, latest-frame slot) | 0.00 | 0.00 | 5.24 |

### Live vision-only trials (zero accessibility tree)

| Provider and model | Mode | Verified | Capture p50 (ms) | Proposal p50 (ms) | Dispatch and verify p50 (ms) | End-to-end p50 / p95 (ms) |
|:--|:--|:--|--:|--:|--:|--:|
| Sarvam `deepseekv4.1-flash-1214` (thinking off) | `on_demand` | 5/5 | 21.26 | 574.9 | 102.18 | 715.9 / 812.8 |
| Sarvam `deepseekv4.1-flash-1214` (thinking off) | `warm_stream` | 5/5 | 0.00 | 826.0 | 103.52 | 945.0 / 1765.6 |
| Siemens `deepseek-v4.1-flash` (`reasoning_effort: "none"`) | `on_demand` | 2/2 | 19.24 | 1027.7 | 108.21 | 1172.2 / 1888.1 |
| Siemens `deepseek-v4.1-flash` (`reasoning_effort: "none"`) | `warm_stream` | 2/2 | 0.00 | 781.7 | 92.33 | 887.1 / 938.0 |

All runs recorded zero wrong-target clicks and zero duplicate presses.
Both providers passed the live move-after-approval check (`vision.target_moved`, `arm_presses=0`) and the live ambiguous duplicate-target check (`action=refuse`, `candidates=2`, `arm_presses=0`).
`--native-checks` passed all nine contract checks (zero canvas AX nodes, capture benchmark, 2x Retina and 1x scaling clicks, warm-stream repaint freshness, stale token replay refusal, ambiguous refusal, moved-target refusal, occlusion refusal, and simulated Screen Recording and PostEvent denial and revocation).
`--permission-denied` verified `screen_recording_denied` on a fresh macOS bundle launch without changing system privacy settings.

## Next R&D priorities

- Measure JPEG versus PNG and 1x logical versus 2x Retina capture to cut encode size and model proposal latency on full-sized app windows.
- Switch pre-dispatch and post-action verification to `warm_stream` frames to bring dispatch and verification below 40 ms.
- Add Skydive-style multi-action Quartz primitives (`drag`, `scroll`, `type_text`, `hotkey`, `release`), `SecureInputFocus` protection, and physical-input preemption, then test multi-step vision-only tasks on ordinary visible macOS apps.
