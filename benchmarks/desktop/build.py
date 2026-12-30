"""Build the release app that the benchmark measures."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from benchmarks.desktop.home import ROOT

_TAURI = "@tauri-apps/cli@2.13.1"
# A second start hands over to the app with the same identifier that already runs, and that would
# be your own Hachi. The feature makes a second start open the closed window, although the app
# runs on a port of its own. The benchmark's app differs from the released one in nothing else.
_IDENTIFIER = "ai.hachi.desktop.benchmark"


def build_app() -> Path:
    """Build the app's bundle.

    Returns:
        The program inside the bundle.

    Raises:
        subprocess.CalledProcessError: If the build fails.
    """
    config = json.dumps({"identifier": _IDENTIFIER})
    command = ["npx", "-y", _TAURI, "build", "--bundles", "app", "--config", config]
    command += ["--features", "window-tests"]
    subprocess.run(command, cwd=ROOT / "desktop", check=True)
    bundle = ROOT / "desktop/target/release/bundle/macos/Hachi.app"
    return bundle / "Contents/MacOS/hachi-desktop"
