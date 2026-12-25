"""Optional macOS Jarvis Computer Use companion bundle installer and manifest.

Jarvis is Hachi's optional macOS Computer Use companion package: core Hachi
installs stay pure Python across Linux, Windows, and macOS, while macOS users
who want native pure-vision desktop automation, the Liquid Glass HUD, and
Jarvis's local Piper voice install the companion bundle into ``<data_dir>/bin``
and ``<data_dir>/voices/jarvis``.
"""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from hachi.core.config import get_hachi_paths
from hachi.core.errors import DesktopError
from hachi.core.security import validate_outbound_url

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    BuildRunner = Callable[[Sequence[str], float], tuple[int, bytes, bytes]]
    DownloadFn = Callable[[str, Path], None]

JARVIS_PACKAGE_NAME = "hachi-jarvis-macos"
JARVIS_BUNDLE_VERSION = "0.2.0"
JARVIS_BUNDLE_ID = "org.opengigantic.hachi.desktop-vision"

_BUNDLE_DIR_NAME = "Hachi Desktop Helper.app"
_MANIFEST_FILENAME = "jarvis-bundle-manifest.json"
_VOICE_SUBDIR = Path("voices") / "jarvis"
_SWIFT_SOURCES = (
    "CanvasFixture.swift",
    "VisionCapture.swift",
    "VisionInput.swift",
    "VisionOverlay.swift",
    "VisionSpeech.swift",
    "VisionSession.swift",
    "VisionPeer.swift",
)

_VOICE_URLS: dict[Literal["medium", "high"], tuple[str, str, str]] = {
    "medium": (
        "en_GB-jarvis-medium.onnx",
        "https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/medium/jarvis-medium.onnx",
        "https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/medium/jarvis-medium.onnx.json",
    ),
    "high": (
        "en_GB-jarvis-high.onnx",
        "https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/high/jarvis-high.onnx",
        "https://huggingface.co/jgkawell/jarvis/resolve/main/en/en_GB/jarvis/high/jarvis-high.onnx.json",
    ),
}

_INFO_PLIST_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>{bundle_id}</string>
    <key>CFBundleExecutable</key><string>desktop-use-vision</string>
    <key>CFBundleName</key><string>Hachi Desktop Helper</string>
    <key>CFBundleShortVersionString</key><string>{version}</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>LSUIElement</key><true/>
    <key>NSMicrophoneUsageDescription</key>
    <string>Jarvis listens for your wake word and steering commands on-device.</string>
    <key>NSSpeechRecognitionUsageDescription</key>
    <string>Jarvis transcribes your spoken commands locally with Apple Speech.</string>
</dict>
</plist>
"""


class JarvisBundleError(DesktopError):
    """Raised when installing, verifying, or removing the optional Jarvis bundle fails."""


class JarvisInstallOptions(BaseModel):
    """Options controlling optional macOS Jarvis companion bundle installation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    with_voice: bool = False
    voice_quality: Literal["medium", "high"] = "medium"
    data_dir: Path | None = None
    source_dir: Path | None = None
    platform_name: str | None = None


class JarvisBundleManifest(BaseModel):
    """Persisted metadata for an installed optional macOS Jarvis companion bundle."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    package_name: str = JARVIS_PACKAGE_NAME
    version: str = JARVIS_BUNDLE_VERSION
    bundle_id: str = JARVIS_BUNDLE_ID
    installed_at: str
    arch: str
    helper_path: str
    helper_sha256: str
    voice_model_name: str | None = None
    voice_model_path: str | None = None
    voice_sha256: str | None = None


def jarvis_bundle_manifest_path(*, data_dir: Path | None = None) -> Path:
    """Return the manifest path inside Hachi's data directory."""
    root = data_dir or get_hachi_paths().data_dir
    return root / "bin" / _MANIFEST_FILENAME


def default_jarvis_voice_path(*, data_dir: Path | None = None) -> Path | None:
    """Locate an installed Jarvis Piper ONNX model inside Hachi's data directory."""
    root = data_dir or get_hachi_paths().data_dir
    voice_dir = root / _VOICE_SUBDIR
    for name in ("en_GB-jarvis-medium.onnx", "jarvis-medium.onnx", "en_GB-jarvis-high.onnx"):
        candidate = voice_dir / name
        if candidate.is_file():
            return candidate
    return None


def read_jarvis_bundle_manifest(*, data_dir: Path | None = None) -> JarvisBundleManifest | None:
    """Load the installed optional Jarvis bundle manifest, or ``None`` if absent/invalid."""
    path = jarvis_bundle_manifest_path(data_dir=data_dir)
    if not path.is_file():
        return None
    try:
        return JarvisBundleManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_build_runner(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
    proc = subprocess.run(  # noqa: S603 - explicit argv list to local xcrun swiftc
        list(argv),
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _default_download(url: str, dest: Path) -> None:
    validate_outbound_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": f"hachi/{JARVIS_BUNDLE_VERSION}"})  # noqa: S310 - URL validated above
    try:
        with urllib.request.urlopen(req, timeout=120.0) as resp, tmp.open("wb") as out:  # noqa: S310 - URL validated above
            shutil.copyfileobj(resp, out)
        tmp.replace(dest)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise JarvisBundleError(
            f"Failed downloading Jarvis voice asset from {url}: {exc}",
            code="desktop.bundle_download_failed",
        ) from exc


def locate_swift_sources(explicit_dir: Path | None = None) -> Path | None:
    """Locate the native Swift helper source directory inside a source checkout."""
    repo_candidates = [
        parent / "tests" / "fixtures" / "desktop_use" / "vision"
        for parent in Path(__file__).resolve().parents
    ]
    candidates = [explicit_dir, *repo_candidates] if explicit_dir is not None else repo_candidates
    for cand in candidates:
        if all((cand / src).is_file() for src in _SWIFT_SOURCES):
            return cand
    return None


def _compile_helper_bundle(
    source_dir: Path,
    app_dir: Path,
    runner: BuildRunner,
) -> Path:
    exe = app_dir / "Contents" / "MacOS" / "desktop-use-vision"
    exe.parent.mkdir(parents=True, exist_ok=True)
    plist = app_dir / "Contents" / "Info.plist"
    plist.write_text(
        _INFO_PLIST_TEMPLATE.format(bundle_id=JARVIS_BUNDLE_ID, version=JARVIS_BUNDLE_VERSION),
        encoding="utf-8",
    )
    argv = [
        "xcrun",
        "swiftc",
        "-warnings-as-errors",
        "-parse-as-library",
        "-target",
        "arm64-apple-macosx26.0",
        *[str(source_dir / src) for src in _SWIFT_SOURCES],
        "-o",
        str(exe),
    ]
    try:
        code, _out, err = runner(argv, 180.0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise JarvisBundleError(
            f"Could not compile native macOS Jarvis helper: {exc}",
            code="desktop.bundle_build_failed",
        ) from exc
    if code != 0 or not exe.is_file():
        detail = err.decode("utf-8", errors="replace").strip() or f"exit {code}"
        raise JarvisBundleError(
            f"Swift helper build failed: {detail}",
            code="desktop.bundle_build_failed",
        )
    return exe


def install_jarvis_bundle(
    options: JarvisInstallOptions | None = None,
    *,
    runner: BuildRunner | None = None,
    downloader: DownloadFn | None = None,
) -> JarvisBundleManifest:
    """Install Hachi's optional macOS Jarvis Computer Use companion bundle."""
    opts = options or JarvisInstallOptions()
    active_platform = opts.platform_name or sys.platform
    if active_platform != "darwin":
        raise JarvisBundleError(
            "The optional Jarvis Computer Use package requires macOS 26+ on Apple silicon.",
            code="desktop.unsupported_platform",
            http_status=400,
        )
    resolved_src = locate_swift_sources(opts.source_dir)
    if resolved_src is None:
        raise JarvisBundleError(
            "Native Swift sources were not found in this installation. "
            "Download a signed Hachi Desktop Helper.app release or run from a source checkout.",
            code="desktop.bundle_sources_missing",
            http_status=404,
        )
    root = opts.data_dir or get_hachi_paths().data_dir
    app_dir = root / "bin" / _BUNDLE_DIR_NAME
    helper_exe = _compile_helper_bundle(resolved_src, app_dir, runner or _default_build_runner)

    voice_name: str | None = None
    voice_path: Path | None = None
    voice_sha: str | None = None
    if opts.with_voice:
        filename, onnx_url, json_url = _VOICE_URLS[opts.voice_quality]
        voice_dir = root / _VOICE_SUBDIR
        voice_path = voice_dir / filename
        dl = downloader or _default_download
        dl(onnx_url, voice_path)
        dl(json_url, voice_dir / f"{filename}.json")
        voice_name = filename
        voice_sha = _sha256_file(voice_path)

    manifest = JarvisBundleManifest(
        installed_at=datetime.now(UTC).isoformat(),
        arch=platform.machine(),
        helper_path=str(helper_exe.resolve()),
        helper_sha256=_sha256_file(helper_exe),
        voice_model_name=voice_name,
        voice_model_path=str(voice_path.resolve()) if voice_path is not None else None,
        voice_sha256=voice_sha,
    )
    manifest_file = jarvis_bundle_manifest_path(data_dir=root)
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(
        json.dumps(manifest.model_dump(), indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def uninstall_jarvis_bundle(
    *,
    remove_voice: bool = False,
    data_dir: Path | None = None,
) -> bool:
    """Remove Hachi's optional macOS Jarvis companion bundle and manifest."""
    root = data_dir or get_hachi_paths().data_dir
    removed = False
    app_dir = root / "bin" / _BUNDLE_DIR_NAME
    if app_dir.exists():
        shutil.rmtree(app_dir)
        removed = True
    manifest_file = jarvis_bundle_manifest_path(data_dir=root)
    if manifest_file.exists():
        manifest_file.unlink()
        removed = True
    if remove_voice:
        voice_dir = root / _VOICE_SUBDIR
        if voice_dir.exists():
            shutil.rmtree(voice_dir)
            removed = True
    return removed
