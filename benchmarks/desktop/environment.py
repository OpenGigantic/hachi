"""Record the computer and the code that the results belong to."""

from __future__ import annotations

import os
import platform
import plistlib
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

from benchmarks.desktop.home import ROOT
from benchmarks.desktop.processes import MEGABYTE

_SAFARI = Path("/Applications/Safari.app/Contents/Info.plist")
_CHROME = Path("/Applications/Google Chrome.app/Contents/Info.plist")


@dataclass(frozen=True, slots=True)
class Environment:
    """When, where, and with which code the benchmark ran."""

    captured_at: str
    hachi_version: str
    git_commit: str
    has_uncommitted_changes: bool
    os: str
    arch: str
    cpu_count: int
    memory_gb: float
    safari: str
    chrome: str | None


def read_environment() -> Environment:
    """Describe this computer. Safari's version stands for the version of WebKit."""
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    return Environment(
        captured_at=datetime.now(UTC).isoformat(timespec="seconds"),
        hachi_version=version("hachi-og"),
        git_commit=_run_git("rev-parse", "HEAD"),
        has_uncommitted_changes=bool(_run_git("status", "--porcelain", "--untracked-files=no")),
        os=f"macOS {platform.mac_ver()[0]}",
        arch=platform.machine(),
        cpu_count=os.cpu_count() or 0,
        memory_gb=memory / MEGABYTE / 1024,
        safari=_read_version(_SAFARI),
        chrome=_read_version(_CHROME) if _CHROME.exists() else None,
    )


def _run_git(*arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _read_version(info: Path) -> str:
    with info.open("rb") as file:
        return str(plistlib.load(file)["CFBundleShortVersionString"])
