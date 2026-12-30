"""Thin binary-only bridge to the standalone macOS ``hachi-jarvis`` companion.

Public Hachi stays pure Python and OS-independent: this module only discovers,
installs, and invokes the compiled ``Hachi Desktop Helper.app`` binary over JSON
stdout pipes without importing any Swift, MLX, or Quartz code.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from hachi.core.config import read_env
from hachi.gateway.schemas.jarvis import (
    JarvisInstallResponse,
    JarvisLocalModelStatus,
    JarvisPermissionsStatus,
    JarvisPreviewResponse,
    JarvisSettingsPane,
    JarvisStatusResponse,
)

_log = logging.getLogger(__name__)

DEFAULT_JARVIS_VERSION = "1.1.0"
DEFAULT_LOCAL_MODEL = "mlx-community/Qwen3.5-9B-4bit"
GITHUB_RELEASE_BASE = "https://github.com/NaMan6122/hachi-desktop-use/releases/latest/download"
APP_BUNDLE_NAME = "Hachi Desktop Helper.app"
_DOWNLOAD_CHUNK_BYTES = 256 * 1024


def _install_root() -> Path:
    return Path.home() / "Library" / "Application Support" / "hachi" / "bin"


def _installed_app_bundle() -> Path:
    return _install_root() / APP_BUNDLE_NAME


def _default_binary_candidates() -> list[Path]:
    candidates: list[Path] = []
    override = read_env("HACHI_JARVIS_BIN")
    if override:
        candidates.append(Path(override).expanduser())
    candidates.append(_installed_app_bundle() / "Contents" / "MacOS" / "hachi-jarvis")
    candidates.append(
        Path("/Applications") / APP_BUNDLE_NAME / "Contents" / "MacOS" / "hachi-jarvis"
    )
    which_path = shutil.which("hachi-jarvis")
    if which_path:
        candidates.append(Path(which_path))
    return candidates


def find_jarvis_binary() -> Path | None:
    """Return the installed ``hachi-jarvis`` executable on macOS, or ``None``."""
    if sys.platform != "darwin":
        return None
    for candidate in _default_binary_candidates():
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _run_jarvis_json(binary: Path, args: list[str], *, timeout: float = 20.0) -> dict[str, object]:
    proc = subprocess.run(  # noqa: S603 -- helper path found by Hachi, argument list, no shell
        [str(binary), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    raw = proc.stdout.strip()
    if not raw:
        return {"ok": proc.returncode == 0, "stderr": proc.stderr.strip()}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"ok": False}
    except json.JSONDecodeError:
        return {"ok": False, "stderr": raw[:240]}


def _read_manifest_version() -> str | None:
    manifest = _install_root() / "jarvis-manifest.json"
    if not manifest.is_file():
        return None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        version = data.get("version")
        return str(version) if isinstance(version, str) and version else None
    except (OSError, json.JSONDecodeError):
        return None


def get_jarvis_status() -> JarvisStatusResponse:
    """Return live installation, permission, and model status for Jarvis."""
    supported = sys.platform == "darwin"
    default_perms = JarvisPermissionsStatus(platform=sys.platform)
    default_model = JarvisLocalModelStatus(model_id=DEFAULT_LOCAL_MODEL)
    if not supported:
        return JarvisStatusResponse(
            supported=False,
            platform=sys.platform,
            installed=False,
            permissions=default_perms,
            local_model=default_model,
        )

    binary = find_jarvis_binary()
    if binary is None:
        return JarvisStatusResponse(
            supported=True,
            platform=sys.platform,
            installed=False,
            permissions=default_perms,
            local_model=default_model,
        )

    payload = _run_jarvis_json(binary, ["status"], timeout=15.0)
    perms_raw = payload.get("permissions")
    perms = (
        JarvisPermissionsStatus.model_validate(perms_raw)
        if isinstance(perms_raw, dict)
        else default_perms
    )
    model_raw = payload.get("local_model")
    model = (
        JarvisLocalModelStatus.model_validate(model_raw)
        if isinstance(model_raw, dict)
        else default_model
    )
    return JarvisStatusResponse(
        supported=True,
        platform=sys.platform,
        installed=True,
        binary_path=str(binary),
        helper_installed=bool(payload.get("helper_installed", False)),
        version=_read_manifest_version() or DEFAULT_JARVIS_VERSION,
        permissions=perms,
        local_model=model,
    )


def _archive_version(archive: Path) -> tuple[int, ...]:
    """Return the version in an archive's name, or an empty tuple when it has no number."""
    match = re.match(r"hachi-desktop-helper-v(\d+(?:\.\d+)*)", archive.name)
    return tuple(int(part) for part in match[1].split(".")) if match else ()


def _find_local_archive() -> Path | None:
    env_archive = read_env("HACHI_JARVIS_ARCHIVE_PATH")
    if env_archive:
        p = Path(env_archive).expanduser()
        if p.is_file():
            return p

    search_roots = [
        Path.cwd() / ".anvaya" / "standalone" / "hachi-desktop-use" / "dist",
        Path.home() / ".local" / "share" / "hachi" / "releases",
    ]
    for root in search_roots:
        if not root.is_dir():
            continue
        archives = root.glob("hachi-desktop-helper-v*-macos-arm64.tar.gz")
        newest = max(archives, key=_archive_version, default=None)
        if newest is not None:
            return newest
    return None


def _extract_app_archive(archive_path: Path, target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hachi-jarvis-extract-") as tmp:
        tmp_dir = Path(tmp)
        with tarfile.open(archive_path, "r:gz") as tf:
            resolved_tmp = tmp_dir.resolve()
            for member in tf.getmembers():
                dest = (tmp_dir / member.name).resolve()
                if resolved_tmp not in dest.parents and dest != resolved_tmp:
                    raise ValueError(f"Unsafe archive entry: {member.name}")
            tf.extractall(path=tmp_dir, filter="data")

        extracted_app = tmp_dir / APP_BUNDLE_NAME
        if not extracted_app.is_dir():
            raise FileNotFoundError(f"{APP_BUNDLE_NAME} not found inside archive")

        final_app = target_dir / APP_BUNDLE_NAME
        if final_app.exists():
            shutil.rmtree(final_app)
        shutil.copytree(extracted_app, final_app, symlinks=True)

    jarvis_bin = final_app / "Contents" / "MacOS" / "hachi-jarvis"
    if jarvis_bin.is_file():
        jarvis_bin.chmod(0o755)
        local_bin = Path.home() / ".local" / "bin"
        local_bin.mkdir(parents=True, exist_ok=True)
        symlink = local_bin / "hachi-jarvis"
        if symlink.is_symlink() or symlink.exists():
            symlink.unlink()
        symlink.symlink_to(jarvis_bin)
    return jarvis_bin


def _progress(stage: str, percent: int, message: str) -> dict[str, object]:
    return {"event": "progress", "stage": stage, "percent": percent, "message": message}


def _download_archive(url: str, target: Path) -> Iterator[dict[str, object]]:
    """Save the archive at ``url`` to ``target`` and yield progress events."""
    if urlsplit(url).scheme not in {"https", "http"}:
        raise ValueError("The archive URL must start with https:// or http://.")
    # The archive is compressed already, and its size has to match Content-Length.
    headers = {"User-Agent": "hachi-gateway/0.4", "Accept-Encoding": "identity"}
    with (
        httpx.stream("GET", url, headers=headers, timeout=120, follow_redirects=True) as response,
        target.open("wb") as file,
    ):
        response.raise_for_status()
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        for chunk in response.iter_raw(_DOWNLOAD_CHUNK_BYTES):
            file.write(chunk)
            done += len(chunk)
            if total > 0:
                done_mb = done / (1024 * 1024)
                total_mb = total / (1024 * 1024)
                yield _progress(
                    "download",
                    min(68, 22 + int((done / total) * 46)),
                    f"Downloaded {done_mb:.1f} MB of {total_mb:.1f} MB.",
                )


def _install_archive(archive: Path, version: str, source: str) -> Iterator[dict[str, object]]:
    """Install the helper from ``archive``, start its service, and yield progress events."""
    yield _progress("extract", 76, "Installing Hachi Desktop Helper into Application Support.")
    jarvis_bin = _extract_app_archive(archive, _install_root())
    manifest = {"version": version, "source": source, "binary": str(jarvis_bin)}
    (_install_root() / "jarvis-manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    yield _progress("verify", 92, "Verifying Jarvis companion binary.")
    _run_jarvis_json(jarvis_bin, ["status"], timeout=15.0)
    _run_jarvis_json(jarvis_bin, ["service", "install"], timeout=15.0)
    yield {
        "event": "complete",
        "stage": "installed",
        "percent": 100,
        "binary_path": str(jarvis_bin),
        "version": version,
        "source": source,
        "message": "Jarvis is installed and running on watch (hold Right Option anytime).",
    }


def iter_install_events(
    *,
    archive_url: str | None = None,
    version: str | None = None,
) -> Iterator[dict[str, object]]:
    """Install the signed macOS Jarvis companion and yield progress events."""
    if sys.platform != "darwin":
        yield {
            "event": "error",
            "stage": "unsupported",
            "percent": 0,
            "message": "Jarvis requires macOS.",
        }
        return

    target_version = (version or DEFAULT_JARVIS_VERSION).strip()
    yield _progress("locate", 12, "Looking for the signed macOS Jarvis companion package.")

    local_archive = _find_local_archive() if not archive_url else None
    try:
        if local_archive is not None:
            yield _progress("download", 48, f"Using verified local package {local_archive.name}.")
            source = f"local:{local_archive.name}"
            yield from _install_archive(local_archive, target_version, source)
            return

        archive_name = f"hachi-desktop-helper-v{target_version}-macos-arm64.tar.gz"
        url = archive_url or f"{GITHUB_RELEASE_BASE}/{archive_name}"
        yield _progress("download", 22, "Downloading Hachi Desktop Helper for Apple Silicon.")
        with tempfile.TemporaryDirectory(prefix="hachi-jarvis-") as folder:
            download = Path(folder) / "helper.tar.gz"
            yield from _download_archive(url, download)
            yield from _install_archive(download, target_version, url)
    except (OSError, ValueError, tarfile.TarError, httpx.HTTPError, httpx.InvalidURL) as exc:
        _log.warning("Jarvis install failed: %s", exc)
        yield {"event": "error", "stage": "failed", "percent": 0, "message": str(exc)}


def install_jarvis_binary(
    *,
    archive_url: str | None = None,
    version: str | None = None,
) -> JarvisInstallResponse:
    """Run the Jarvis companion installation synchronously and return the final result."""
    last: dict[str, object] = {}
    for event in iter_install_events(archive_url=archive_url, version=version):
        last = event
    ok = last.get("event") == "complete"
    return JarvisInstallResponse(
        ok=ok,
        installed=ok or find_jarvis_binary() is not None,
        binary_path=str(last["binary_path"]) if isinstance(last.get("binary_path"), str) else None,
        version=str(last["version"]) if isinstance(last.get("version"), str) else None,
        source=str(last.get("source") or ""),
        detail=str(last.get("message") or ""),
    )


def request_jarvis_permissions(
    *,
    request_prompt: bool = True,
    open_settings: JarvisSettingsPane | None = None,
) -> JarvisPermissionsStatus:
    """Probe and optionally trigger macOS permission prompts via the Jarvis binary."""
    binary = find_jarvis_binary()
    if binary is None:
        return JarvisPermissionsStatus(platform=sys.platform)
    args = ["permissions"]
    if request_prompt:
        args.append("--request")
    if open_settings:
        args.extend(["--open-settings", open_settings])
    payload = _run_jarvis_json(binary, args, timeout=15.0)
    if "screen_recording" in payload:
        return JarvisPermissionsStatus.model_validate(payload)
    return JarvisPermissionsStatus(platform=sys.platform)


def iter_pull_model_events(model_id: str = DEFAULT_LOCAL_MODEL) -> Iterator[dict[str, object]]:
    """Stream NDJSON download progress from ``hachi-jarvis models --pull``."""
    binary = find_jarvis_binary()
    if binary is None:
        yield {"event": "error", "error": "Jarvis binary is not installed yet."}
        return

    proc = subprocess.Popen(  # noqa: S603 -- helper path found by Hachi, argument list, no shell
        [str(binary), "models", "--model", model_id, "--pull"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for raw_line in proc.stdout or ():
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    yield parsed
            except json.JSONDecodeError:
                continue
        rc = proc.wait(timeout=15.0)
        if rc != 0:
            err_text = proc.stderr.read().strip() if proc.stderr else ""
            yield {"event": "error", "error": err_text or f"Model download exited with code {rc}."}
    finally:
        if proc.poll() is None:
            proc.terminate()


def run_jarvis_preview(seconds: float = 4.0) -> JarvisPreviewResponse:
    """Play a safe Liquid Glass HUD takeover preview via the installed Jarvis binary."""
    binary = find_jarvis_binary()
    if binary is None:
        return JarvisPreviewResponse(
            ok=False, duration_s=0.0, detail="Jarvis binary is not installed."
        )
    payload = _run_jarvis_json(
        binary, ["preview-hud", "--seconds", f"{seconds:.1f}"], timeout=seconds + 15.0
    )
    ok = bool(payload.get("ok", False))
    dur_val = payload.get("duration_s")
    dur = float(dur_val) if isinstance(dur_val, (int, float)) else 0.0
    detail = str(payload.get("error") or payload.get("stderr") or "")
    return JarvisPreviewResponse(ok=ok, duration_s=dur, detail=detail)
