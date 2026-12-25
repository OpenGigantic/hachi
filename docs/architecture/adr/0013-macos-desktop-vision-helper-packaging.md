# ADR-0013: Package the macOS desktop vision helper as an opt-in app bundle

- Status: Proposed
- Date: 2026-12-26
- Deciders: Hachi maintainers (approval pending)
- Related: [ADR-0006](0006-lock-the-tech-stack.md), [ADR-0007](0007-keep-the-engine-synchronous.md), [ADR-0011](0011-action-receipts-verification-undo-worker-pack-v2.md), and [ADR-0012](0012-ship-rust-as-an-optional-wheel.md)

## Context

Hachi's native macOS computer-use capability operates on pixels using `ScreenCaptureKit`, `CGEvent`, non-activating `AppKit` overlays, and macOS 26 on-device `Speech.framework` without relying on the Accessibility tree.
Apple's Transparency, Consent, and Control (TCC) grants Screen Recording, Accessibility/PostEvent, Microphone, and Speech Recognition permissions per signed bundle identifier and code signature.
Running ad-hoc compiled binaries from temporary paths invalidates TCC grants on rebuild and forces repeated system prompts.
At the same time, Hachi's main Python package (`hachi-og`) must continue to build and install cleanly on Linux, Windows, and macOS without requiring Xcode or a Swift toolchain.

## Decision

Keep `hachi-og`'s default Python wheel, source distribution, and dependency list independent of Swift, Piper ONNX weights, and macOS frameworks.
Position Jarvis as Hachi's optional macOS Computer Use companion package (`hachi-jarvis-macos`): users who install Hachi on macOS opt in via `hachi desktop install [--with-voice]` to download or build the separate macOS arm64 application bundle (`Hachi Desktop Helper.app`, bundle identifier `org.opengigantic.hachi.desktop-vision`) plus an optional verified manifest (`jarvis-bundle-manifest.json`) and local `en_GB-jarvis-medium.onnx` Piper voice weights under `<data_dir>/voices/jarvis/`.
Release distributions sign `Hachi Desktop Helper.app` with a Developer ID Application certificate and notarize it so macOS TCC permissions survive upgrades.
Include `LSUIElement=true`, `NSMicrophoneUsageDescription`, and `NSSpeechRecognitionUsageDescription` in `Info.plist`, and keep the helper process outside the main Python process over versioned newline-delimited JSON pipes (`v=1`) so the planned Rust core (ADR-0012) can drive the same helper without rewriting macOS API bindings.

Resolve the helper binary in deterministic order via `hachi.core.devices.resolve_desktop_helper_path`:

1. Explicit `[desktop].helper_path` in `settings.toml`.
2. `HACHI_DESKTOP_HELPER` environment variable.
3. Installed user bundle at `<data_dir>/bin/Hachi Desktop Helper.app/Contents/MacOS/desktop-use-vision`.
4. `hachi-desktop-vision` on `PATH`.

Surface helper availability, macOS Screen Recording TCC status (via `--check-permission`), on-device Apple Speech readiness, and local Piper TTS readiness in `hachi doctor` and `hachi desktop status`.
Keep `[desktop].enabled` off by default and block desktop tools in the `sandbox` permission tier.

## Alternatives considered

1. Compile Swift inside `hatch_build.py` during `pip install hachi-og`.
   That would break source installs on Linux, Windows, and macOS hosts without Xcode Command Line Tools and tie Python release wheels to macOS SDK versions.
2. Bind `ScreenCaptureKit`, `AppKit`, and `Speech.framework` directly from Python via PyObjC.
   PyObjC adds heavy runtime dependencies, lacks clean Swift 6 concurrency bindings for macOS 26 `SpeechAnalyzer` and `SCStream`, and cannot give TCC a dedicated signed helper bundle distinct from the user's terminal emulator.
3. Move desktop vision into the optional Rust wheel from ADR-0012.
   The Rust wheel is scoped to pure synchronous decisions and parsing with no OS side effects; keeping OS permissions and event injection behind a bounded pipe preserves process isolation and clean crash recovery.

## Consequences

- Existing installs on Linux, Windows, and macOS stay unchanged with zero new runtime dependencies.
- macOS users who opt into `hachi desktop` install one signed `.app` bundle (or build locally during development) and grant TCC permissions once against a stable bundle identifier.
- `hachi doctor` and `hachi desktop status` diagnose missing helper binaries, denied Screen Recording permissions, and unconfigured local Piper voice models before a desktop turn runs.
- Release automation will need a dedicated macOS arm64 signing and notarization job once the maintainer approves Developer ID credentials.
