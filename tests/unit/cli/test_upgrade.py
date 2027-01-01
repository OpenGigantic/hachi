"""Tests for the `hachi upgrade` command and its install-manager detection."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.commands.upgrade import UpgradePlan, detect_upgrade, run_upgrade
from hachi.cli.main import app

runner = CliRunner()


def test_detect_uv_tool_from_launcher_inside_uv_tools() -> None:
    launcher = Path("/Users/dest/.local/share/uv/tools/hachi-og/bin/hachi")
    plan = detect_upgrade(launcher, has_uv=True, has_pipx=False)
    assert plan == UpgradePlan(command=("uv", "tool", "upgrade", "hachi-og"))


def test_detect_pipx_from_launcher_inside_pipx_venvs() -> None:
    launcher = Path("/Users/dest/.local/bin/hachi")
    target = Path("/Users/dest/.local/share/pipx/venvs/hachi-og/bin/hachi")
    plan = detect_upgrade(launcher, has_uv=False, has_pipx=True, launcher_target=target)
    assert plan == UpgradePlan(command=("pipx", "upgrade", "hachi-og"))


def test_detect_pip_fallback_when_no_tool_manager_is_available() -> None:
    launcher = Path("/usr/local/bin/hachi")
    plan = detect_upgrade(launcher, has_uv=False, has_pipx=False)
    assert plan == UpgradePlan(
        command=(sys.executable, "-P", "-m", "pip", "install", "--upgrade", "hachi-og")
    )


def test_launcher_location_decides_manager_when_both_are_available() -> None:
    launcher = Path("/Users/dest/.local/bin/hachi")
    target = Path("/Users/dest/.local/share/pipx/venvs/hachi-og/bin/hachi")
    plan = detect_upgrade(launcher, has_uv=True, has_pipx=True, launcher_target=target)
    assert plan.command[0] == "pipx"
    uv_target = Path("/Users/dest/.local/share/uv/tools/hachi-og/bin/hachi")
    plan = detect_upgrade(launcher, has_uv=True, has_pipx=True, launcher_target=uv_target)
    assert plan.command[0] == "uv"


def test_run_upgrade_calls_subprocess_without_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(command: list[str]) -> int:
        calls.append(command)
        return 0

    monkeypatch.setattr("hachi.cli.commands.upgrade.subprocess_run", fake_run)
    plan = UpgradePlan(command=("uv", "tool", "upgrade", "hachi-og"))
    assert run_upgrade(plan) == 0
    assert calls == [["uv", "tool", "upgrade", "hachi-og"]]


def test_upgrade_command_reports_plan_and_success(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = Path("/Users/dest/.local/share/uv/tools/hachi-og/bin/hachi")
    calls: list[list[str]] = []
    monkeypatch.setattr(
        "hachi.cli.commands.upgrade.shutil.which",
        lambda name: "/opt/homebrew/bin/uv" if name == "uv" else None,
    )
    monkeypatch.setattr(
        "hachi.cli.commands.upgrade.find_launcher",
        lambda: launcher,
    )
    monkeypatch.setattr(
        "hachi.cli.commands.upgrade.resolve_launcher_target",
        lambda _launcher: launcher,
    )
    monkeypatch.setattr(
        "hachi.cli.commands.upgrade.subprocess_run",
        lambda command: calls.append(command) or 0,
    )

    result = runner.invoke(app, ["upgrade"])

    assert result.exit_code == 0, result.output
    assert "uv tool upgrade hachi-og" in result.output
    assert "Upgrade complete" in result.output
    assert calls == [["uv", "tool", "upgrade", "hachi-og"]]


def test_upgrade_command_exits_with_manager_failure_code(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = Path("/usr/local/bin/hachi")
    monkeypatch.setattr("hachi.cli.commands.upgrade.shutil.which", lambda _name: None)
    monkeypatch.setattr("hachi.cli.commands.upgrade.find_launcher", lambda: launcher)
    monkeypatch.setattr(
        "hachi.cli.commands.upgrade.resolve_launcher_target",
        lambda _launcher: launcher,
    )
    monkeypatch.setattr(
        "hachi.cli.commands.upgrade.subprocess_run",
        lambda *_args, **_kwargs: 7,
    )

    result = runner.invoke(app, ["upgrade"])

    assert result.exit_code == 7
    assert "Upgrade failed" in result.output
