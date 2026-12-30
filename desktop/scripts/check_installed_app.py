# /// script
# requires-python = ">=3.11"
# ///
"""Start an installed desktop app on Windows or Linux, and check that it works and quits.

It needs a screen, such as the virtual one of ``xvfb-run``, and on Linux a window manager.

Usage:
    uv run desktop/scripts/check_installed_app.py PROGRAM PICTURE
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PORT = 18787
ADDRESS = f"http://127.0.0.1:{PORT}"
_START_SECONDS = 120
_SHOW_SECONDS = 15
_QUIT_SECONDS = 60
_NO_TOKEN = "The gateway accepts none of the tokens"
_IS_WINDOWS = sys.platform == "win32"
_TAKE_PICTURE = """
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$area = [Windows.Forms.SystemInformation]::VirtualScreen
$picture = New-Object Drawing.Bitmap $area.Width, $area.Height
[Drawing.Graphics]::FromImage($picture).CopyFromScreen(0, 0, 0, 0, $picture.Size)
$picture.Save($env:PICTURE)
"""


def is_answering() -> bool:
    """Return whether the gateway answers and serves the web UI."""
    try:
        with urllib.request.urlopen(f"{ADDRESS}/", timeout=2) as answer:
            return b"<title>" in answer.read()
    except OSError:
        return False


def create_profile(home: Path) -> dict[str, str]:
    """Create the folders of a new user in ``home``, and return the variables that name them.

    The gateway's token is in Hachi's ``.env`` file, which the app has to find by itself.
    """
    local, roaming = home / "AppData" / "Local", home / "AppData" / "Roaming"
    configuration = home / ".config"
    settings = (local if _IS_WINDOWS else configuration) / "hachi"
    for folder in (local, roaming, settings):
        # Windows names no folder that doesn't exist, and the app can't start without them.
        folder.mkdir(parents=True, exist_ok=True)
    (settings / ".env").write_text(f"HACHI_GATEWAY_API_TOKEN={secrets.token_hex(32)}\n")
    return {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(local),
        "APPDATA": str(roaming),
        "XDG_CONFIG_HOME": str(configuration),
    }


def wait_until_served(app: subprocess.Popen[bytes]) -> None:
    """Wait until the gateway answers, and stop if the app ends before."""
    deadline = time.monotonic() + _START_SECONDS
    while not is_answering():
        if app.poll() is not None:
            sys.exit(f"The app ended while it was starting ({app.returncode})")
        if time.monotonic() > deadline:
            sys.exit(f"The web UI wasn't served after {_START_SECONDS} seconds")
        time.sleep(0.5)


def wait_until_stopped() -> None:
    """Wait until the gateway no longer answers."""
    deadline = time.monotonic() + _QUIT_SECONDS
    while is_answering():
        if time.monotonic() > deadline:
            sys.exit(f"The gateway still ran {_QUIT_SECONDS} seconds after the app had quit")
        time.sleep(0.5)


def take_picture(file: Path) -> None:
    """Save what is on the screen."""
    if _IS_WINDOWS:
        command = ["powershell", "-NoProfile", "-Command", _TAKE_PICTURE]
        subprocess.run(command, env={**os.environ, "PICTURE": str(file)}, check=True)
    else:
        subprocess.run(["import", "-window", "root", str(file)], check=True)


def close_window(pid: int) -> None:
    """Close the app's window as a person does."""
    if _IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid)], check=True)
    else:
        subprocess.run(["wmctrl", "-c", "Hachi"], check=True)


def main() -> int:
    """Run the check that the arguments ask for."""
    program, picture = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    home = Path(tempfile.mkdtemp())
    environment = {**os.environ, **create_profile(home)}
    environment |= {"HACHI_DESKTOP_PORT": str(PORT), "HACHI_SECRET_STORE": "dotenv"}
    started = time.monotonic()
    app = subprocess.Popen([program], env=environment)
    try:
        wait_until_served(app)
        print(f"The web UI is served after {time.monotonic() - started:.1f} seconds")
        time.sleep(_SHOW_SECONDS)
        take_picture(picture)
        if app.poll() is not None:
            sys.exit(f"The app ended by itself ({app.returncode})")
        if any(_NO_TOKEN in log.read_text(errors="replace") for log in home.rglob("*.log")):
            sys.exit("The app didn't find the gateway's token")
        close_window(app.pid)
        app.wait(_QUIT_SECONDS)
        wait_until_stopped()
    except SystemExit:
        take_picture(picture)
        raise
    finally:
        for log in home.rglob("*.log"):
            print(f"== {log.name}\n{log.read_text(errors='replace')[-3000:]}")
        if app.poll() is None:
            app.kill()
    print("The app quit, and its gateway stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
