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
