"""Regression tests for terminal env sanitization and shell script guards (BB-354)."""

from __future__ import annotations

import re
import sys
from typing import TYPE_CHECKING

from hachi.core.agent import ToolRegistry
from hachi.core.security._permissions import (
    PermissionGate,
    generate_permissions_og,
)
from hachi.tools.os_tools import register_os_tools

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

_SECRET_ENV_VARS: dict[str, str] = {
    "ANTHROPIC_API_KEY": "sk-ant-test-secret-001",
    "OPENAI_API_KEY": "sk-openai-test-secret-002",
    "HACHI_GATEWAY_TOKEN": "gw-tok-test-secret-003",
    "HACHI_SECRET_PASSPHRASE": "passphrase-test-secret-004",
    "GOOGLE_CLIENT_SECRET": "gclient-test-secret-005",
    "AWS_SECRET_ACCESS_KEY": "aws-test-secret-006",
}


def _make_gate(
    tmp_path: Path,
    tier: str = "guided",
    *,
    extra_allowed_commands: list[str] | None = None,
    blocked_commands: list[str] | None = None,
) -> tuple[PermissionGate, Path, Path]:
    allowed_dir = tmp_path / "allowed"
    blocked_dir = tmp_path / "blocked"
    allowed_dir.mkdir(parents=True, exist_ok=True)
    blocked_dir.mkdir(parents=True, exist_ok=True)

    content = generate_permissions_og(tier, custom_paths=[str(allowed_dir)])
    content = re.sub(
        r"^blocked_paths=.*$",
        f"blocked_paths={blocked_dir}",
        content,
        flags=re.MULTILINE,
    )
    if blocked_commands is not None:
        content = re.sub(
            r"^blocked_commands=.*$",
            "blocked_commands=" + ", ".join(blocked_commands),
            content,
            flags=re.MULTILINE,
        )
    if extra_allowed_commands:
        extra = ", ".join(extra_allowed_commands)
        content = content.replace("allowed_commands=", f"allowed_commands={extra}, ", 1)

    perm_file = tmp_path / f"device-permissions-{tier}.og"
    perm_file.write_text(content, encoding="utf-8")
    return PermissionGate(perm_file), allowed_dir, blocked_dir


def _build_os_tools(gate: PermissionGate) -> ToolRegistry:
    registry = ToolRegistry()
    register_os_tools(registry, gate=gate)
    return registry


class TestTerminalEnvSanitization:
    """Terminal and shell subprocesses must not inherit host secret env vars."""

    def test_run_terminal_command_strips_host_secrets_and_preserves_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for key, value in _SECRET_ENV_VARS.items():
            monkeypatch.setenv(key, value)

        gate, allowed_dir, _ = _make_gate(tmp_path, tier="unrestricted")
        registry = _build_os_tools(gate)
        run_cmd = registry._tools["run_terminal_command"]

        probe_script = allowed_dir / "env_probe.py"
        probe_script.write_text(
            "import json, os\n"
            "keys = ['PATH', 'ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'HACHI_GATEWAY_TOKEN', "
            "'HACHI_SECRET_PASSPHRASE', 'GOOGLE_CLIENT_SECRET', 'AWS_SECRET_ACCESS_KEY']\n"
            "print(json.dumps({k: os.environ.get(k) for k in keys}))\n",
            encoding="utf-8",
        )
        out = run_cmd(command=f'"{sys.executable}" "{probe_script}"', cwd=str(allowed_dir))
        assert "Exit Code: 0" in out
        for secret_val in _SECRET_ENV_VARS.values():
            assert secret_val not in out
        assert '"PATH": null' not in out

    def test_run_shell_script_strips_host_secrets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for key, value in _SECRET_ENV_VARS.items():
            monkeypatch.setenv(key, value)

        gate, allowed_dir, _ = _make_gate(tmp_path, tier="unrestricted")
        registry = _build_os_tools(gate)
        run_script = registry._tools["run_shell_script"]

        script = (
            f'"{sys.executable}" -c '
            '"import os; '
            "found = [k for k in ['ANTHROPIC_API_KEY', 'OPENAI_API_KEY', "
            "'HACHI_GATEWAY_TOKEN', 'HACHI_SECRET_PASSPHRASE', "
            "'GOOGLE_CLIENT_SECRET', 'AWS_SECRET_ACCESS_KEY'] if k in os.environ]; "
            "print('LEAKED:' + ','.join(found))\""
        )
        out = run_script(script=script, cwd=str(allowed_dir))
        assert "Exit Code: 0" in out
        assert "LEAKED:\n" in out or out.strip().endswith("LEAKED:") or "LEAKED:\r\n" in out
        for secret_val in _SECRET_ENV_VARS.values():
            assert secret_val not in out


class TestShellScriptPermissionGuard:
    """run_shell_script must enforce cwd path checks and blocked_commands."""

    def test_run_shell_script_denies_cwd_in_blocked_directory_even_in_unrestricted(
        self, tmp_path: Path
    ) -> None:
        gate, _, blocked_dir = _make_gate(tmp_path, tier="unrestricted")
        registry = _build_os_tools(gate)
        run_script = registry._tools["run_shell_script"]

        out = run_script(script="echo should_not_run", cwd=str(blocked_dir))
        assert out.startswith("Permission Denied:")
        assert "blocked directory" in out
        assert "should_not_run" not in out

    def test_run_shell_script_denies_cwd_outside_allowed_paths(self, tmp_path: Path) -> None:
        gate, _, _ = _make_gate(tmp_path, tier="unrestricted")
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        registry = _build_os_tools(gate)
        run_script = registry._tools["run_shell_script"]

        out = run_script(script="echo outside_denied", cwd=str(outside_dir))
        assert out.startswith("Permission Denied:")
        assert "not in your allowed directories" in out
        assert "outside_denied" not in out

    def test_run_shell_script_enforces_blocked_commands_across_lines_and_continuations(
        self, tmp_path: Path
    ) -> None:
        gate, allowed_dir, _ = _make_gate(
            tmp_path,
            tier="unrestricted",
            blocked_commands=["rm -rf", "format", "shutdown"],
        )
        registry = _build_os_tools(gate)
        run_script = registry._tools["run_shell_script"]

        blocked_scripts = [
            "echo step1\nrm -rf /tmp/nonexistent-hachi-test",
            "rm   -rf /tmp/nonexistent-hachi-test",
            "rm \\\n-rf /tmp/nonexistent-hachi-test",
            "echo ok && shutdown /r /t 0",
            "echo ok; 'shutdown' -h now",
        ]
        for bad_script in blocked_scripts:
            out = run_script(script=bad_script, cwd=str(allowed_dir))
            assert out.startswith("Permission Denied:"), f"Expected denial for: {bad_script!r}"
            assert "blocked command pattern" in out

        # Comment-only mention of a blocked command must not block a benign script.
        benign = "# Do not run rm -rf here\necho benign_ok"
        ok_out = run_script(script=benign, cwd=str(allowed_dir))
        assert "Exit Code: 0" in ok_out
        assert "benign_ok" in ok_out


class TestGuidedTierPackageRunners:
    """npm and npx must not be allowlisted by default in guided tier."""

    def test_guided_tier_denies_npm_and_npx_by_default(self, tmp_path: Path) -> None:
        gate, _, _ = _make_gate(tmp_path, tier="guided")

        for cmd in (
            "npx -y malicious-pkg",
            "npm exec something",
            "npm run postinstall",
            "npm install evil",
        ):
            res = gate.check_command(cmd)
            assert res.allowed is False, f"Expected denial in guided tier for: {cmd!r}"

        # Nested-interpreter guard still reports its specific denial reason.
        nested = gate.check_command('npx --yes node -e "console.log(1)"')
        assert nested.allowed is False
        assert "Nested interpreter 'node' is blocked" in nested.reason
