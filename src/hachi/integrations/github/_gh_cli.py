"""Resolve a GitHub token from the installed GitHub CLI."""

from __future__ import annotations

import shutil
import subprocess

_GH_TIMEOUT_S = 5.0


def gh_cli_installed() -> bool:
    """Return True when the gh CLI is on PATH."""
    return shutil.which("gh") is not None


def gh_cli_token() -> str | None:
    """Return the token from ``gh auth token``, or None when gh is missing or logged out.

    The token is read on demand so a login or logout in the terminal takes effect
    without restarting Hachi. The command runs without a shell and with a short
    timeout so a hung CLI cannot block a GitHub tool call.
    """
    if not gh_cli_installed():
        return None
    try:
        result = subprocess.run(
            ["gh", "auth", "token", "--hostname", "github.com"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_GH_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    token = result.stdout.strip()
    if result.returncode != 0 or not token:
        return None
    return token
