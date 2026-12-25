#!/bin/bash
set -eu

vision_dir=$(cd -- "$(dirname -- "$0")" && pwd)
worktree_root=$(cd -- "$vision_dir/../../../.." && pwd)
output_dir=$(mktemp -d "${ANV_SCRATCH_DIR:-${TMPDIR:-/tmp}}/hachi-desktop-vision.XXXXXX")
trap 'rm -rf "$output_dir"' EXIT

app="$output_dir/Hachi Vision Fixture.app"
mkdir -p "$app/Contents/MacOS"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>org.opengigantic.hachi.desktop-vision-fixture</string>
    <key>CFBundleExecutable</key><string>desktop-use-vision</string>
    <key>CFBundleName</key><string>Hachi Vision Fixture</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>NSMicrophoneUsageDescription</key><string>Hachi listens for your wake word and voice commands on-device.</string>
    <key>NSSpeechRecognitionUsageDescription</key><string>Hachi transcribes your voice commands locally with Apple Speech.</string>
</dict>
</plist>
PLIST

xcrun swiftc -warnings-as-errors -parse-as-library \
    -target arm64-apple-macosx26.0 \
    "$vision_dir/CanvasFixture.swift" \
    "$vision_dir/VisionCapture.swift" \
    "$vision_dir/VisionInput.swift" \
    "$vision_dir/VisionOverlay.swift" \
    "$vision_dir/VisionSpeech.swift" \
    "$vision_dir/VisionSession.swift" \
    "$vision_dir/VisionPeer.swift" \
    -o "$app/Contents/MacOS/desktop-use-vision"

case "${1:-}" in
    --native-checks)
        "$app/Contents/MacOS/desktop-use-vision" --native-checks --scratch-dir "$output_dir"
        ;;
    --permission-denied)
        /usr/bin/open -g -n -W -o "$output_dir/reply.jsonl" -a "$app" --args --check-permission
        python3 - "$output_dir/reply.jsonl" <<'PY'
import json
import sys
from pathlib import Path

reply = json.loads(Path(sys.argv[1]).read_bytes())
if reply != {"v": 1, "error": "screen_recording_denied"}:
    sys.exit(f"Expected screen_recording_denied, got {reply!r}")
print("macOS Screen Recording denial verified without changing privacy settings.")
PY
        ;;
    --live-trial)
        shift
        if [ -z "${UV_PROJECT_ENVIRONMENT:-}" ] && [ -d "$worktree_root/.venv" ]; then
            export UV_PROJECT_ENVIRONMENT="$worktree_root/.venv"
        fi
        UV_NO_SYNC=1 uv run python \
            "$vision_dir/vision_runner.py" \
            --peer "$app/Contents/MacOS/desktop-use-vision" \
            --scratch-dir "$output_dir" \
            "$@"
        ;;
    --real-apps)
        shift
        if [ -z "${UV_PROJECT_ENVIRONMENT:-}" ] && [ -d "$worktree_root/.venv" ]; then
            export UV_PROJECT_ENVIRONMENT="$worktree_root/.venv"
        fi
        UV_NO_SYNC=1 uv run python \
            "$vision_dir/real_app_runner.py" \
            --peer "$app/Contents/MacOS/desktop-use-vision" \
            --scratch-dir "$output_dir" \
            "$@"
        ;;
    *)
        echo "Use --native-checks, --permission-denied, --live-trial, or --real-apps [args]." >&2
        exit 2
        ;;
esac
