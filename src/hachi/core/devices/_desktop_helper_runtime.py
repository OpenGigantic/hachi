"""Native macOS desktop vision helper resolution and TCC readiness diagnostics.

Resolves the signed/installed macOS Swift helper binary according to ADR-0013
without coupling Hachi's default Python wheel to Swift build toolchains, and
probes macOS Screen Recording readiness plus local Apple Speech and Piper TTS
availability for ``hachi doctor`` and ``hachi desktop status``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.config import get_hachi_paths, read_env
from hachi.core.devices._apple_speech import AppleSpeechTranscriber
from hachi.core.devices._piper_speech import PiperSpeechConfig, PiperSpeechSynthesizer

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    PermissionRunner = Callable[[Sequence[str], float], tuple[int, bytes, bytes]]

_BUNDLE_REL_PATH = (
    Path("bin") / "Hachi Desktop Helper.app" / "Contents" / "MacOS" / "desktop-use-vision"
)
_PATH_BINARY_NAME = "hachi-desktop-vision"


@dataclass(frozen=True, slots=True)
class DesktopHelperCheck:
    """Readiness snapshot for native macOS desktop vision and local speech."""

    platform_supported: bool
    helper_path: str | None
    helper_found: bool
    screen_recording: bool | None
    apple_speech_configured: bool
    piper_tts_configured: bool
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Serialize to JSON-compatible primitives for CLI/doctor output."""
        return {
            "platform_supported": self.platform_supported,
            "helper_path": self.helper_path,
            "helper_found": self.helper_found,
            "screen_recording": self.screen_recording,
            "apple_speech_configured": self.apple_speech_configured,
            "piper_tts_configured": self.piper_tts_configured,
            "notes": list(self.notes),
        }


def resolve_desktop_helper_path(configured_path: str | None = None) -> Path | None:
    """Locate the native macOS desktop vision helper in ADR-0013 precedence order."""
    candidates: list[Path] = []
    if configured_path and configured_path.strip():
        candidates.append(Path(configured_path).expanduser())
    env_path = read_env("HACHI_DESKTOP_HELPER")
    if env_path and env_path.strip():
        candidates.append(Path(env_path).expanduser())
    candidates.append(get_hachi_paths().data_dir / _BUNDLE_REL_PATH)
    on_path = shutil.which(_PATH_BINARY_NAME)
    if on_path:
        candidates.append(Path(on_path))

    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def _default_permission_runner(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
    proc = subprocess.run(  # noqa: S603 - explicit argv list to local native helper, no shell
        list(argv),
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _parse_permission_reply(raw_line: bytes) -> tuple[bool | None, str | None]:
    try:
        parsed = json.loads(raw_line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "Desktop helper returned malformed JSON during permission check."
    if not isinstance(parsed, dict):
        return None, "Desktop helper returned an unexpected permission payload."
    if parsed.get("verified") is True:
        return True, None
    err = parsed.get("error")
    if err == "screen_recording_denied":
        return (
            False,
            "Screen Recording permission is not granted. Enable it in "
            "System Settings > Privacy & Security > Screen & System Audio Recording.",
        )
    return None, f"Desktop helper reported permission state: {err!r}."


def _probe_screen_recording(
    helper: Path,
    runner: PermissionRunner,
) -> tuple[bool | None, str | None]:
    try:
        code, stdout, stderr = runner([str(helper), "--check-permission"], 5.0)
    except subprocess.TimeoutExpired:
        return None, "Helper permission check timed out."
    except OSError as exc:
        return None, f"Could not execute desktop helper: {exc}"

    raw_line = stdout.strip().splitlines()[-1] if stdout.strip() else b""
    if not raw_line:
        detail = stderr.decode("utf-8", errors="replace").strip() or f"exit {code}"
        return None, f"Desktop helper returned no permission status ({detail})."
    return _parse_permission_reply(raw_line)


def probe_desktop_environment(
    *,
    helper_path: str | None = None,
    piper_config: PiperSpeechConfig | None = None,
    platform: str | None = None,
    runner: PermissionRunner | None = None,
) -> DesktopHelperCheck:
    """Inspect native macOS desktop helper, Screen Recording TCC, and local speech."""
    active_platform = platform or sys.platform
    piper_cfg = piper_config or PiperSpeechConfig.from_env()
    piper_ready = PiperSpeechSynthesizer(piper_cfg).is_configured()
    notes: list[str] = []

    if active_platform != "darwin":
        notes.append("Native macOS vision desktop use requires macOS 26+ on Apple silicon.")
        return DesktopHelperCheck(
            platform_supported=False,
            helper_path=None,
            helper_found=False,
            screen_recording=None,
            apple_speech_configured=False,
            piper_tts_configured=piper_ready,
            notes=tuple(notes),
        )

    resolved = resolve_desktop_helper_path(helper_path)
    if resolved is None:
        notes.append(
            "Desktop vision helper not found. Set [desktop].helper_path, "
            "HACHI_DESKTOP_HELPER, or install Hachi Desktop Helper.app (see ADR-0013)."
        )
        return DesktopHelperCheck(
            platform_supported=True,
            helper_path=None,
            helper_found=False,
            screen_recording=None,
            apple_speech_configured=False,
            piper_tts_configured=piper_ready,
            notes=tuple(notes),
        )

    screen_ok, screen_note = _probe_screen_recording(resolved, runner or _default_permission_runner)
    if screen_note:
        notes.append(screen_note)
    apple_ready = AppleSpeechTranscriber(resolved).is_configured()
    if not piper_ready:
        notes.append(
            "Local Jarvis Piper TTS is not configured (set [voice].piper_bin and "
            "[voice].piper_model or HACHI_PIPER_BIN / HACHI_PIPER_MODEL)."
        )
    return DesktopHelperCheck(
        platform_supported=True,
        helper_path=str(resolved),
        helper_found=True,
        screen_recording=screen_ok,
        apple_speech_configured=apple_ready,
        piper_tts_configured=piper_ready,
        notes=tuple(notes),
    )
