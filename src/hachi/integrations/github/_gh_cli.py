"""Resolve a GitHub token from the installed GitHub CLI."""

from __future__ import annotations

import shutil
import subprocess

_GH_TIMEOUT_S = 5.0


def _gh_cli_path() -> str | None:
    """Return the full path of the gh CLI, or None when it is not on PATH."""
    return shutil.which("gh")


def gh_cli_installed() -> bool:
    """Return True when the gh CLI is on PATH."""
    return _gh_cli_path() is not None


def gh_cli_token() -> str | None:
    """Return the token from ``gh auth token``, or None when gh is missing or logged out.

    The token is read on demand so a login or logout in the terminal takes effect
    without restarting Hachi. The command runs without a shell and with a short
    timeout so a hung CLI cannot block a GitHub tool call.
    """
    gh_path = _gh_cli_path()
    if not gh_path:
        return None
    try:
        result = subprocess.run(  # noqa: S603 -- resolved gh path, fixed arguments, shell=False
            [gh_path, "auth", "token", "--hostname", "github.com"],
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
