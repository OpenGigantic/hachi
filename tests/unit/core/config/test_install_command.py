"""The command that adds an extra fits the way Hachi was installed."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.config import install_command


@pytest.mark.parametrize(
    ("marker", "command"),
    [
        ("venv/uv-receipt.toml", "uv tool install 'hachi-og[files]'"),
        ("venv/pipx_metadata.json", "pipx install --force 'hachi-og[files]'"),
        ("uv.lock", "uv sync --inexact --extra files --project '{folder}'"),
        ("venv/pyvenv.cfg", "pip install 'hachi-og[files]'"),
    ],
)
def test_the_command_fits_the_installation(tmp_path: Path, marker: str, command: str) -> None:
    """BB-453: `pip install` doesn't change what `uv tool` and `pipx` installed."""
    folder = tmp_path / "my hachi"
    (folder / "venv").mkdir(parents=True)
    (folder / marker).touch()

    assert install_command("files", folder / "venv") == command.replace("{folder}", str(folder))
