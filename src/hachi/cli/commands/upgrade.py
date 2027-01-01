"""Upgrade the installed Hachi package with the manager that installed it."""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import typer
from rich.console import Console

from hachi.core.config import outside_start_folder

PACKAGE_NAME = "hachi-og"

console = Console()


@dataclass(frozen=True, slots=True)
class UpgradePlan:
    """The command that upgrades the installed package.

    Attributes:
        command: The executable and arguments, without a shell.
    """

    command: tuple[str, ...]

    @property
    def display(self) -> str:
        """Return the command as users would type it."""
        return " ".join(self.command)


def find_launcher() -> Path:
    """Return the path to the running Hachi launcher."""
    found = outside_start_folder(shutil.which("hachi"))
    if found:
        return Path(found).resolve()
    return Path(sys.argv[0]).resolve()


def resolve_launcher_target(launcher: Path) -> Path:
    """Follow symlinks to find the real launcher installed by a manager."""
    try:
        return launcher.resolve(strict=True)
    except OSError:
        return launcher


def detect_upgrade(
    launcher: Path,
    *,
    has_uv: bool,
    has_pipx: bool,
    launcher_target: Path | None = None,
) -> UpgradePlan:
    """Choose an upgrade command from the launcher location and available managers."""
    target = launcher_target if launcher_target is not None else resolve_launcher_target(launcher)
    parts = target.parts
    in_uv_tool = "uv" in parts and "tools" in parts
    in_pipx = "pipx" in parts
    if has_uv and in_uv_tool:
        return UpgradePlan(command=("uv", "tool", "upgrade", PACKAGE_NAME))
    if has_pipx and in_pipx:
        return UpgradePlan(command=("pipx", "upgrade", "hachi-og"))
    if has_uv and not in_pipx:
        return UpgradePlan(command=("uv", "tool", "upgrade", PACKAGE_NAME))
    if has_pipx:
        return UpgradePlan(command=("pipx", "upgrade", PACKAGE_NAME))
    # With -P, Python doesn't take a pip from the folder that Hachi was started in (BB-1082).
    return UpgradePlan(
        command=(sys.executable, "-P", "-m", "pip", "install", "--upgrade", PACKAGE_NAME)
    )


def subprocess_run(command: list[str]) -> int:
    """Run an upgrade command and return its exit code."""
    # S603: the command is built from fixed manager names and this process's
    # interpreter path, never from user input, and the shell is never used.
    completed = subprocess.run(command, shell=False, check=False)  # noqa: S603
    return completed.returncode


def run_upgrade(plan: UpgradePlan) -> int:
    """Run the upgrade and return the manager's exit code."""
    return subprocess_run(list(plan.command))


def upgrade() -> None:
    """Upgrade Hachi to the latest published version."""
    launcher = find_launcher()
    target = resolve_launcher_target(launcher)
    has_uv = outside_start_folder(shutil.which("uv")) is not None
    has_pipx = outside_start_folder(shutil.which("pipx")) is not None
    plan = detect_upgrade(launcher, has_uv=has_uv, has_pipx=has_pipx, launcher_target=target)
    console.print(f"Upgrading Hachi with: {plan.display}")
    code = run_upgrade(plan)
    if code != 0:
        console.print(f"Upgrade failed with exit code {code}.")
        raise typer.Exit(code)
    console.print("Upgrade complete. Run 'hachi --version' to check the version.")


def register(app: typer.Typer) -> None:
    """Add the upgrade command to the CLI app."""
    app.command()(upgrade)
