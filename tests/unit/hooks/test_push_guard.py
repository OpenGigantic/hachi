"""The hook that keeps agents from pushing to the main branch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).resolve().parents[3] / ".claude" / "hooks" / "bash_guard.py"


def _exit_status(command: str, project: Path) -> int:
    """Run the hook as Claude Code does, for a project without an approval."""
    finished = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps({"tool_input": {"command": command}}),
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(project)},
        text=True,
        capture_output=True,
    )
    return finished.returncode


@pytest.mark.parametrize(
    "command",
    [
        "git push origin main",
        "git push origin master",
        "git push -u origin MAIN",
        "git push --force origin main",
        "git push origin +main",
        "git push origin 'main'",
        "git push origin HEAD:main",
        "git push origin HEAD:refs/heads/main",
        "git push origin HEAD:heads/master",
        "git push origin main-desktop:main",
        "git push origin main-desktop main",
        "git push origin :main",
        "git push origin --delete main",
        "git push origin main; git status",
        "git -C /somewhere push origin main",
        "git push origin/main",
    ],
)
def test_a_push_to_the_main_branch_is_blocked(command: str, tmp_path: Path) -> None:
    assert _exit_status(command, tmp_path) == 2


@pytest.mark.parametrize(
    "command",
    [
        "git push -u origin main-desktop",
        "git push origin HEAD:main-desktop",
        "git push origin HEAD:refs/heads/main-desktop",
        "git push origin feat/main-window",
        "git push origin fix/master-key",
        "git push origin release/main",
        "git push origin feature/x",
    ],
)
def test_a_branch_whose_name_only_contains_main_can_be_pushed(command: str, tmp_path: Path) -> None:
    """BB-1496: a hyphen or slash next to the word made another branch look like main."""
    assert _exit_status(command, tmp_path) == 0
