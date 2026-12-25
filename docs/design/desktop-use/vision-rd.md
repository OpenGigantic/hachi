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

## Phase 2 R&D: format scaling, warm verification, and real macOS apps

### Format and scale matrix on `warm_stream` (thinking off, n=4 per cell)

Switching pre-dispatch patch checks and post-click visual readback to `warm_stream` (`latestFrame()` plus `waitForFrame(afterSequence:)`) cut `dispatch+verify` p50 from 102.18 ms to 30.95 ms (3.3x faster).

| Format and scale | Resolution | Payload (KB) | Verified | Encode p50 (ms) | Proposal p50 (ms) | Dispatch and verify p50 (ms) | End-to-end p50 / p95 (ms) |
|:--|:--|--:|:--|--:|--:|--:|--:|
| `png` at 2.0x | 960x704 | 134.7 | 4/4 | 6.18 | 416.0 | 30.95 | 491.7 / 775.6 |
| `png` at 1.0x | 480x352 | 52.2 | 4/4 | 1.87 | 500.8 | 41.48 | 548.0 / 571.6 |
| `jpeg` (q=0.80) at 2.0x | 960x704 | 39.0 | 4/4 | 1.45 | 417.5 | 30.99 | 457.2 / 627.7 |
| `jpeg` (q=0.80) at 1.0x | 480x352 | 16.7 | 4/4 | 0.64 | 417.9 | 41.81 | 467.0 / 562.8 |

JPEG (q=0.80) at 1.0x cut frame payload by 8.1x (134.7 KB to 16.7 KB) and encode time by 9.7x (6.18 ms to 0.64 ms) with zero wrong-target clicks and the tightest end-to-end p95 (562.8 ms).

### Shared control and input primitives

`VisionInput.swift` adds stateful Quartz primitives (`click` left/right/double, `move`, `drag`, `scroll`, `type_text`, `hotkey`, `release`), `SecureInputFocus` protection (`IsSecureEventInputEnabled()` refusing keyboard injection with `secure_input_active`), and a listen-only `CGEvent` `PhysicalInputMonitor` that ignores synthetic events tagged with `0x48414348` and immediately releases held inputs and refuses queued actions with `user_interrupted` when physical human input arrives.
`--native-checks` now verifies all 11 deterministic native checks, including `SecureInputFocus` and physical-input preemption.

### Live multi-step trials on ordinary macOS apps (zero accessibility tree)

Run with `bash tests/fixtures/desktop_use/vision/run_vision.sh --real-apps --provider sarvam --model deepseekv4.1-flash-1214 --image-format jpeg --capture-scale 1.0`:

- TextEdit (`thinking=off`, 5 steps): visually clicked the editor area, selected all (`cmd+a`), typed `"Vision handoff check 2026"`, saved (`cmd+s`), and reported done.
  Independent disk readback matched exact bytes (0.00 ms capture, 0.85 to 1.56 ms JPEG encode, 12.6 to 14.0 KB frames, 30.0 to 37.9 ms dispatch, 474 to 796 ms proposal).
  An earlier run with `"Hachi"` triggered macOS TextEdit's default spelling autocorrect (`"Hachi"` to `"Sachi"`), confirming that production Cocoa text entry needs an autocorrect or paste-based guard similar to Skydive's `PeriodSubstitutionGuard`.
- Calculator (`27 * 14`, pixel clicks only, zero keyboard shortcuts): with `thinking=off`, the model hit `2`, `7`, and `x` accurately but drifted by one vertical button row on the dense 5x4 circular keypad (`1` vs `4`, `=` vs `+`), detected the error visually, and cleared to retry.
  With `--reasoning low` (`reasoning_effort: "low"`), the model completed `2 -> 7 -> x -> 1 -> 4 -> = -> 378` in 7 steps with zero missed clicks (0.00 ms capture, 0.83 to 1.63 ms JPEG encode, 23.2 to 24.5 KB frames, 22.5 to 29.4 ms Quartz dispatch, 530 to 2248 ms proposal), verified against independent clipboard readback (`378`).

## Phase 3 R&D: paste guard, focus-safe overlay, and complex real apps

### Hardening additions

- `VisionInput.swift` adds clipboard-preserving `pasteText` (snapshots all `NSPasteboard.general` item types, pastes via `cmd+v`, and restores the user's clipboard cleanly) plus double-Escape (`Esc x2` within 1 s) emergency abort in `PhysicalInputMonitor`.
- `VisionOverlay.swift` adds a non-activating, click-through transparent `NSPanel` (`VisionOverlayHUD`) showing an armed top-center pill and a 250 ms click reticle at each dispatched desktop point without stealing focus or tripping occlusion checks.
- `VisionCapture.swift` adds `maxDimension` proportional scaling (default 1280 px) so wide Retina windows (Spotify 1206x715, Godot 1295x859) stay compact while `PictureToDesktopTransform` preserves exact sub-point click mapping.
- `VisionSession.swift` adds `listVisibleAppWindows` and `switchTarget` (using `NSRunningApplication.activate()` plus `kAXFrontmostAttribute` so background `.accessory` helpers can activate approved apps under macOS cooperative activation), invalidating observations and bumping `DisplayFrameFence` on every switch.
- `--native-checks` now verifies 13 deterministic checks, adding non-activating overlay focus/click verification and `pasteText` clipboard restoration.

### Live complex-app trials (zero accessibility tree, overlay active)

All trials ran with Sarvam `deepseekv4.1-flash-1214`, `warm_stream`, `jpeg` (`max_dimension=1280`), `--overlay`, and adaptive reasoning (`thinking=off` first, escalating to `reasoning_effort="low"` only if needed):

- TextEdit (`"Hachi vision handoff 2026"` via `paste_text`, 5 steps, `thinking=off`): exact bytes `"Hachi vision handoff 2026"` verified on disk with zero macOS autocorrect corruption (0.00 ms capture, 0.90 to 1.45 ms encode, 12.6 to 14.0 KB frames, 32 to 116 ms dispatch).
- Spotify (1206x715 Electron/CEF window, `thinking=off`): first-shot Play/Pause hit at `(640, 700)` (0.00 ms capture, 3.52 ms encode, 154.4 KB, 1133.1 ms proposal, 49.14 ms dispatch), visually verified `icon_diff = 0.0903`, read the visible track title, and toggled back to restore playback state.
- Godot Engine (`main.tscn - DQ HD-2D Demo - Godot Engine`, 1295x859 custom canvas editor, `thinking=off`): first-shot hit on the top-right Run Project Play triangle at `(1084, 20)` (0.00 ms capture, 3.16 ms encode, 124.3 KB, 1103.6 ms proposal, 40.54 ms dispatch), spawning distinct foreground game window `DQ HD-2D Demo (DEBUG)` (`749x438`).
  Independent window listing verified both editor and game windows stayed alive at T+5s and T+15s and left the game open.

## Phase 4 (DU-04): opt-in Hachi engine integration

The verified vision protocol, approval scope, and ADR-0011 action-receipt pipeline now live in `src/hachi/core/devices/`:

- `src/hachi/core/errors.py`: adds `DesktopError(HachiError)` domain base.
- `src/hachi/core/devices/_desktop_receipts.py`: frozen ADR-0011 receipt models (`DesktopActionReceipt`, `DesktopApprovalScope`, `DesktopControlMode`, `ReceiptSink`, `InMemoryReceiptSink`) with `redact_secrets` scrubbing and SHA-256 canonical input hashing (never storing raw screenshots or typed text).
- `src/hachi/core/devices/_desktop_vision_protocol.py`: strict Pydantic v2 wire models, `picture_pixel_to_desktop_point`, `parse_desktop_step_proposal`, `DesktopVisionTransport` protocol, and synchronous `DesktopVisionPipeTransport`.
- `src/hachi/core/devices/_desktop_vision.py`: `DesktopVisionSession` enforcing per-session app allowlists, keyboard/paste policy toggles, action budgets, `stop()` invalidation, automatic temporary frame cleanup, and one ADR-0011 receipt per side-effecting action (zero receipts on read-only calls).

All three modules pass strict mypy (`mypy-strict-gate.ini`), stay under the 600-line limit with zero ruff complexity findings, and are exported lazily through `hachi.core.devices`.

## Phase 5: full-display capture and opt-in agent tools

- `VisionCapture.swift`, `VisionSession.swift`, and `VisionPeer.swift` now support full-display `ScreenCaptureKit` capture (`SCContentFilter(display:excludingApplications:exceptingWindows:)` excluding our helper overlay PID) via `list_displays`, `observe_display`, and `--pipe --desktop`, sharing the same `WarmWindowStream`, `DisplayFrameFence`, `SecureInputFocus`, and `PhysicalInputMonitor` guardrails.
  `--native-checks` now verifies 14 deterministic checks including full-display `warm_stream` capture.
- `src/hachi/core/devices/_desktop_vision_transport.py` separates `DesktopVisionPipeTransport` from `_desktop_vision_protocol.py` so every core device module stays well below the 600-line limit with zero complexity findings.
- `DesktopApprovalScope.allow_full_display` defaults to `False`, requiring explicit opt-in before `DesktopVisionSession.observe_display` can capture the whole screen.
- `src/hachi/tools/desktop_tools.py` exposes four opt-in `ToolRegistry` tools (`desktop_list_windows`, `desktop_observe`, `desktop_act`, `desktop_stop`), blocked in `sandbox` tier and returning structured JSON with ADR-0011 receipt ids.

## Phase 6: true reasoning execution inside Hachi's ExecutionLoop

### Engine and native upgrades

- `src/hachi/core/llm/_multimodal.py`: preserves canonical base64 `image` blocks inside `tool_result` for `OpenAICompatibleClient`, adds optional `reasoning_effort` and `thinking` request flags, and caps `estimate_block_chars` for base64 images so `MemoryManager` does not trigger false compaction on visual turns.
- `src/hachi/core/agent/_image_window.py`: keeps only the latest two image blocks when building each outgoing `ExecutionLoop` request while leaving persisted history untouched.
- `VisionSession.swift` and `VisionPeer.swift`: add `launch_app` (`NSWorkspace`), native 2x Retina `inspect_region` crops with direct sub-region click mapping, `wait` settle semantics, and `symbolic_hotkey` navigation.
  `--native-checks` now verifies 16 deterministic checks.
- `src/hachi/core/devices/_desktop_vision_ops.py` and `src/hachi/tools/desktop_tools.py`: add opt-in `inline_images=True` (`ToolResultBlocks`), `desktop_inspect`, `launch_app`, `symbolic_hotkey`, `wait`, default center coordinates for `scroll`, and ordered fail-fast `actions` batches with settled post-batch frame capture.

### Measured before vs after on cold-desktop calculator (zero hints)

Goal: `"Open the macOS Calculator app, compute 27 * 14 by clicking its on-screen buttons, and tell me the displayed result."`

| Run | Mode | Result | Turns | Elapsed (s) | Input tokens |
|:--|:--|:--|--:|--:|--:|
| Step 1 baseline | `thinking=off`, single-step, no eviction | Timeout after `=` | 26 | 41.76 | 220,697 |
| Step 1 baseline | `reasoning_effort=low`, `max_tokens=1024` | Truncated at step 13 | 13 | 24.67 | 60,908 |
| Phase 6 `ExecutionLoop` | `reasoning_effort=low`, batches + N=2 eviction | Exact `378` (8 receipts) | 4 | 6.95 | 3,304 |

Phase 6 cut cold-desktop latency by 6.0x (41.76 s to 6.95 s), turns by 6.5x (26 to 4), and input tokens by 66.8x (220,697 to 3,304) with zero missed clicks.

## Phase 7: on-device speech and menu bar orb

- `VisionSpeech.swift`: ports JARVIS's `swabble-jarvis.patch` `UtteranceController` onto Apple's macOS 26 `Speech.framework` (`AVAudioEngine` -> `SpeechAnalyzer` + `SpeechTranscriber`) with wake-word latching, multi-chunk accumulation, silence endpointing, validity filtering, and in-memory NDJSON echo gating (eliminating stale state-file polling).
  A single shared `AVAudioEngine` tap feeds both speech recognition and live RMS mic levels.
- `VisionOverlay.swift`: adds a non-activating draggable Aurora orb panel (`idle | heard | thinking | acting | speaking | stopped`) with live transcript caption pill and native macOS menu bar `NSStatusItem` inside the helper PID so `ScreenCaptureKit` and occlusion checks automatically exclude it without stealing focus.
  `--native-checks` now verifies 18 deterministic checks.
- `src/hachi/core/devices/_apple_speech.py` and `src/hachi/core/providers/_apple_speech_provider.py`: expose on-device offline file transcription (`AppleSpeechProvider` implementing `SpeechProvider`) and live wake-word / push-to-talk NDJSON events (`AppleSpeechListener`) strictly decoupled from `DesktopVisionSession`.

## Phase 8: live multi-app evaluation and defect hardening

Zero-hint human workflows ran through Hachi's real `ExecutionLoop` with the Aurora orb active and `reasoning_effort="low"` across nine macOS apps (zero Accessibility tree):

| Workflow | Result | Turns | Elapsed (s) | Input tokens |
|:--|:--|--:|--:|--:|
| Chrome Wikipedia (`Voyager 1`) -> TextEdit memo | Pass (disk verified) | 9 | 11.65 | 13,089 |
| System Settings (`General -> About`) | Pass (0 failed receipts) | 4 | 6.33 | 9,989 |
| Spotify (search and play `Interstellar`) | Pass (`Cornfield Chase`) | 11 | 19.65 | 16,892 |
| Safari -> `web.whatsapp.com` (read-only) | Pass (zero chat clicks) | 6 | 16.86 | 7,281 |
| Godot Engine (cold -> Project Manager -> Editor -> Run) | Pass (`DQ HD-2D Demo`) | 10 | 16.31 | 11,846 |
| 3-app invoice (`Preview -> Calculator -> TextEdit`) | Pass (disk verified, 0 failed) | 15 | 20.17 | 27,229 |

### Observed defects fixed in phase 8

- Post-launch window animation race (`BB-361`): `VisionSession.launchApp` now waits for two consecutive matching `CGWindowBounds` samples (up to 650 ms), and `desktop_tools._dispatch_launch` waits 350 ms before auto-capturing so macOS open/resize animations do not trip `DisplayFrameFence` on turn 2.
- Multi-window app raise (`BB-362`): `VisionSession.switchTarget` now calls `raiseAXWindowMatchingBounds` (`kAXMainAttribute` + `kAXRaiseAction`) so switching to a specific `window_id` in multi-window apps like TextEdit or Chrome raises that exact window.
- Child-window spawn turn loss: `desktop_tools._json_error` attaches up to six `visible_windows` entries whenever `desktop.wrong_window` fires so the agent switches directly to newly spawned editor/sheet windows without an extra `desktop_list_windows` turn.
- Missing navigation keys and fuzzy app launch: `VisionInput.swift` adds `pageup`, `pagedown`, `home`, `end`, and `f1` through `f12`, and `VisionSession.swift` resolves friendly app prefixes across standard application roots and `~/Downloads`.
- Takeover resume and high-risk confirmation: `VisionOverlay.swift` adds a `Resume Desktop Session` menu bar item, `DesktopApprovalScope.require_confirm_for_risky` enforces opt-in `desktop.confirmation_required` (`needs_approval` ADR-0011 receipts) on delete/send actions, and `recommend_reasoning_effort` escalates from `low` to `medium` on retries or dense repeated targets.

## Phase 9: latency micro-optimizations and voice companion

### Desktop vision micro-optimizations

Five bottlenecks in the native Swift helper and Python batching layer were eliminated and measured on Apple silicon (macOS 27.4, 2.0x Retina):

- Lazy zero-copy `WarmWindowStream` (`VisionCapture.swift`): `stream(_:didOutputSampleBuffer:of:)` previously copied the full 4 to 16 MB BGRA pixel buffer 30 times per second even while idle, and `waitForFrame` polled with a 5 ms `Task.sleep` loop.
  The stream now retains a zero-copy `CVPixelBuffer` reference (`SendablePixelBuffer`), materializes and caches a `CGImage` only when `latestFrame()` or a waiter requests it, and wakes `waitForFrame(afterSequence:timeoutMs:)` immediately through a `CheckedContinuation`.
- Cache-first `ensureWarmDisplayStream` (`VisionSession.swift`): previously ran `SCShareableContent` XPC (`makeDisplayFilter`) on every `observeDisplay` call before checking if the warm stream already matched.
  Checking the cached `warmStreamDisplay` first cut warm 1440 px full-display `observe_display` (JPEG q=0.75, n=15) to 8.26 ms wall p50 (0.00 ms capture p50, 4.62 ms encode p50).
- Zero-encode intra-batch `rearm` (`VisionSession.swift::rearmObservation`, `VisionPeer.swift`, `_desktop_vision_transport.py`, `_desktop_vision_ops.py`): `run_desktop_action_batch` previously encoded and wrote a full JPEG to disk between every step in a batch even though no model sees intermediate frames.
  Intermediate batch steps now issue a token-only `rearm` call that validates `DisplayFrameFence`, `SecureInputFocus`, and `PhysicalInputMonitor` in memory with 0 bytes encoded and 0 disk writes (3.20 ms wall p50, 5.34 ms p95, n=15).
  `--native-checks` now verifies 19 deterministic checks including `rearmObservation` click dispatch.
- Single-shot 16 KiB `paste_text` and tightened Quartz timings (`VisionInput.swift`, `_desktop_vision_protocol.py`, `_desktop_vision_transport.py`): `DesktopStepProposal` and `DesktopVisionPipeTransport` now keep `type_text` capped at 512 UTF-8 bytes while allowing `paste_text` up to 16,384 UTF-8 bytes (pipe frame limit raised to 64 KiB), eliminating multi-turn chunked pastes for long documents.
  Quartz input micro-delays were tightened (`move` 3 ms, `click` 6 ms, `hotkey` 6 ms, `pasteText` 4 ms pre / 35 ms post) while preserving synchronous `NSPasteboard` restoration.
- Adaptive settle budgets and thread-safe pipe I/O (`_desktop_vision_ops.py::recommend_settle_ms`, `desktop_tools.py`, `_desktop_vision_transport.py`): fixed 160 ms post-action settles were replaced with action-typed timeouts (50 ms for `type_text` and `paste_text`, 60 ms for `scroll`, 120 ms for `click` and `hotkey`, 140 ms for `switch_window`, 350 ms for `launch_app`), navigation JPEG quality defaults to 0.75 (2x Retina `desktop_inspect` remains 0.85), and `DesktopVisionPipeTransport._exchange` serializes pipe I/O with a `threading.RLock` so concurrent Aurora orb state updates from background speech threads never interleave with `ExecutionLoop` calls.

### Measured phase 9 native micro-benchmarks (n=15)

| Operation | Wall p50 (ms) | Capture p50 (ms) | Encode p50 (ms) | Payload |
|:--|:--|--:|--:|--:|
| Warm full-display `observe_display` (1440 px JPEG q=0.75) | 8.26 | 0.00 | 4.62 | 349.9 KB |
| Zero-encode intra-batch `rearm` (display scope) | 3.20 | 0.00 | 0.00 | 0 B |
| Warm window `warm_stream` (`--native-checks`, 956x704, n=30) | 0.00 (p95 0.26) | 0.00 | 10.41 (PNG) | in-memory |

### Decoupled local neural voice companion

Jarvis voice output stays independent of `DesktopVisionSession` and plugs into Hachi's existing `SpeechProvider` interface:

- `src/hachi/core/devices/_piper_speech.py`: provides `PiperSpeechConfig` (resolved via `HACHI_PIPER_BIN`, `HACHI_PIPER_MODEL`, `HACHI_PIPER_CONFIG`, and `HACHI_PIPER_LENGTH_SCALE`), `PiperSpeechSynthesizer` (warm resident `piper -m <model> -d <tempdir>` worker keeping the ONNX model loaded in memory across utterances), `JarvisVoiceCompanion` (owned single-worker non-blocking inline narrator with `barge_in()`, `wait_until_quiet()`, and `on_state_change` callbacks for Aurora orb / Swabble echo-gating), plus `drain_steering_notes` and `format_steering_directive` for injecting live spoken user guidance between `ExecutionLoop` turns.
- `src/hachi/core/providers/_piper_speech_provider.py`: exposes `PiperSpeechProvider` implementing `SpeechProvider` (`Capability.TEXT_TO_SPEECH`) with `resilient_call` and `HealthRecorder`.

Default cadence matches `jarvis-rs` (`en_GB-jarvis-medium.onnx` from `jgkawell/jarvis` with `length_scale=1.035`, `noise_scale=0.667`, `noise_w_scale=0.8`, `sentence_silence=0.24`).
Measured on-device synthesis latency with the `jgkawell/jarvis` Piper ONNX models on Apple silicon:

| Voice model (`jgkawell/jarvis`) | Model size | Cold first utterance (ms) | Warm utterance (ms) |
|:--|:--|--:|--:|
| `jarvis-medium.onnx` (recommended for inline narration) | 61 MB | 415.0 | 37.6 |
| `jarvis-high.onnx` (highest vocal fidelity) | 109 MB | 639.8 | 291.5 |

Download the authentic Jarvis voice models from Hugging Face (`jgkawell/jarvis`) and point Hachi at them via environment settings:

```bash
mkdir -p ~/.hachi/voices/jarvis
curl -fsSL "https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/medium/jarvis-medium.onnx" -o ~/.hachi/voices/jarvis/jarvis-medium.onnx
curl -fsSL "https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/medium/jarvis-medium.onnx.json" -o ~/.hachi/voices/jarvis/jarvis-medium.onnx.json
export HACHI_PIPER_BIN="$(which piper)"
export HACHI_PIPER_MODEL="$HOME/.hachi/voices/jarvis/jarvis-medium.onnx"
```

## Phase 10: product wiring, CLI launcher, and helper packaging

- `src/hachi/core/config/_settings.py` and `settings.example.toml`: add opt-in `[desktop]` (`DesktopSettings`) and local `[voice]` (`apple` STT and `piper` TTS with `jarvis-rs` cadence defaults).
- `src/hachi/core/providers/_local_speech_factory.py` and `src/hachi/core/providers/speech.py`: wire `build_stt_provider` (`"apple"` -> `AppleSpeechProvider`) and `build_tts_provider` (`"piper"` -> `PiperSpeechProvider`).
- `src/hachi/core/devices/_desktop_helper_runtime.py`: resolves the signed helper bundle in deterministic order (`[desktop].helper_path` -> `HACHI_DESKTOP_HELPER` -> `<data_dir>/bin/Hachi Desktop Helper.app` -> `PATH`) and probes macOS Screen Recording TCC plus local speech readiness.
- `src/hachi/cli/commands/desktop.py` and `src/hachi/cli/commands/diagnostics.py`: expose `hachi desktop status`, `hachi desktop run "<goal>"` (with `--app`, `--full-display`, `--orb`, `--jarvis`, `--confirm-risky`), and `desktop_and_voice` TCC checks in `hachi doctor`.
- `docs/architecture/adr/0013-macos-desktop-vision-helper-packaging.md`: records the separate signed/notarized `.app` bundle packaging decision (DU-05).

## Phase 11: optional companion package, liquid glass HUD, and live steering

### Bundling strategy and storyline

Jarvis is packaged as Hachi's optional macOS Computer Use companion (`hachi-jarvis-macos`) so core Hachi stays pure Python across every OS:

- `src/hachi/core/devices/_jarvis_bundle.py` and `src/hachi/cli/commands/desktop.py`: add `hachi desktop install [--with-voice] [--voice-quality medium|high]` and `hachi desktop uninstall [--remove-voice]`.
  Installing writes `Hachi Desktop Helper.app` (`LSUIElement=true`, `org.opengigantic.hachi.desktop-vision`) and a SHA-256 `jarvis-bundle-manifest.json` under `<data_dir>/bin/`, and `--with-voice` downloads the `jgkawell/jarvis` Piper model into `<data_dir>/voices/jarvis/` for zero-config auto-discovery by `PiperSpeechConfig.from_env()`.

### Liquid glass toolkit and virtual cursor

- `tests/fixtures/desktop_use/vision/VisionOverlay.swift`: adds a full-display, non-activating, click-through `LiquidGlassCanvasView` (`ignoresMouseEvents = true`, helper PID automatically excluded from `ScreenCaptureKit` and occlusion checks) rendering a state-reactive iridescent screen-edge Liquid Glass perimeter with animated specular sweeps, a floating frosted top status pill, expanding dual-ring click ripples, and Retina inspect scanline frames.
- `VisionOverlay.swift` and `VisionInput.swift`: render Jarvis's own animated Liquid Glass virtual cursor (smooth glide interpolation, luminous comet trail, press pulse, and `"Jarvis"` badge) while `StatefulQuartzExecutor` snapshots and restores the user's physical OS pointer (`CGWarpMouseCursorPosition` + `noteSyntheticEvent`) on every click, drag, and scroll so the user's own cursor stays parked.

### Inline occasional narration and live wake-word steering

- `VisionSpeech.swift` and `VisionPeer.swift`: add `SpeechWakeConfig.allowSteeringWhileBusy` (`--steering` on `--speech-pipe`) and `"jarvis"` wake aliases so users can say `"Jarvis, ..."` while Hachi is thinking or acting while keeping strict echo gating during `.speaking`.
- `src/hachi/core/devices/_jarvis_steering.py`: adds `JarvisNarrationPolicy` (throttled occasional milestone speech, default 4.5 s cooldown) and `JarvisSteeringCoordinator` (echo-gating sync to `AppleSpeechListener`, wake barge-in, natural steering acknowledgement, and live steering directive injection into `ExecutionLoop` between turns via `hachi desktop run --jarvis steer`).
- `--native-checks` now verifies 21 deterministic contract checks, adding Liquid Glass + Virtual Jarvis Cursor + physical user cursor preservation (#20) and live mid-task `"Jarvis"` steering with speaking echo gating (#21).

## Remaining ship checklist

- Provision Developer ID signing and notarization credentials in CI for `Hachi Desktop Helper.app` releases (ADR-0013).
- Evaluate optional `IOHIDPostEvent` relative mouse injection if 3D pointer-locked apps enter scope.
