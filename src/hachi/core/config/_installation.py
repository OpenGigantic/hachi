"""Tell how this copy of Hachi was installed."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

# What a tool adds for the model, which otherwise tries to install the part (BB-776).
ONLY_THE_USER_INSTALLS = (
    "Only the user can install it, and not with your tools. Tell them how, or offer something "
    "that works without it."
)

# `desktop/scripts/bundle_runtime.py` leaves this file in the Python that the desktop app carries.
_DESKTOP_APP_MARKER = "hachi-desktop-app.txt"


def install_command(extra: str, environment: Path | None = None) -> str:
    """Return the command that adds one of Hachi's extras to this installation.

    ``uv tool`` and ``pipx`` each keep Hachi in an environment of its own, which
    ``pip install`` doesn't change.

    Args:
        extra: The name of the extra, such as ``files``.
        environment: The Python environment Hachi runs in. The current one by default.
    """
    root = environment or Path(sys.prefix)
    package = f"'hachi-og[{extra}]'"
    if (root / "uv-receipt.toml").is_file():
        return f"uv tool install {package}"
    if (root / "pipx_metadata.json").is_file():
        return f"pipx install --force {package}"
    if (root.parent / "uv.lock").is_file():
        project = shlex.quote(str(root.parent))
        return f"uv sync --inexact --extra {extra} --project {project}"
    return f"pip install {package}"


def how_to_add(extra: str, instruction: str, environment: Path | None = None) -> str:
    """Return the part of a message that says how to get what one of Hachi's extras adds.

    The desktop app is read-only, so no command adds an extra to it (BB-1483).

    Args:
        extra: The name of the extra, such as ``memory``.
        instruction: What to say where a command adds the extra, with ``{command}`` in its place.
        environment: The Python environment Hachi runs in. The current one by default.

    Returns:
        The instruction with the command, or what to do instead in the desktop app. It has no
        period at the end.
    """
    root = environment or Path(sys.prefix)
    if (root / _DESKTOP_APP_MARKER).is_file():
        return (
            "The desktop app doesn't include this feature. To use it, install Hachi for the "
            f"command line with `uv tool install 'hachi-og[{extra}]'`, quit the app, and run "
            "`hachi serve`"
        )
    return instruction.replace("{command}", install_command(extra, root))
