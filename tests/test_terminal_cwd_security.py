"""Regression tests for BB-341: cwd and non-file command enforcement in run_terminal_command."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools.os_tools import _make_guarded_run_terminal


def _make_gate(
    tmp_path: Path,
    allowed: Path,
    blocked: Path,
    *,
    tier: str = "guided",
    allow_write: bool = False,
    allow_delete: bool = True,
) -> PermissionGate:
    content = generate_permissions_og(tier, custom_paths=[str(allowed)])
    lines = [
        f"blocked_paths={blocked}" if line.startswith("blocked_paths=") else line
        for line in content.splitlines()
    ]
    updated = (
        "\n".join(lines)
        .replace("allow_write=true", f"allow_write={'true' if allow_write else 'false'}")
        .replace("allow_delete=true", f"allow_delete={'true' if allow_delete else 'false'}")
    )
    perms = tmp_path / "device-permissions.og"
    perms.write_text(updated, encoding="utf-8")
    return PermissionGate(perms)


class TestTerminalCwdEnforcement:
    """Ensure run_terminal_command enforces PermissionGate on cwd for all commands."""

    @pytest.mark.parametrize(
        "command",
        [
            "git status --short -uall",
            "git init .",
            "echo probe",
            "which python",
        ],
    )
    def test_denies_any_command_when_cwd_is_blocked(self, tmp_path: Path, command: str) -> None:
        allowed = tmp_path / "workspace"
        blocked = tmp_path / "blocked_ssh"
        allowed.mkdir()
        blocked.mkdir()
        (blocked / "id_rsa").write_text("SECRET_SSH_KEY", encoding="utf-8")

        gate = _make_gate(tmp_path, allowed, blocked, allow_write=False)
        tool = _make_guarded_run_terminal(gate)

        result = tool(command=command, cwd=str(blocked))
        assert result.startswith("Permission Denied:")
        assert not (blocked / ".git").exists()
        assert "id_rsa" not in result

    @pytest.mark.parametrize(
        "command",
        [
            "git status --short -uall",
            "git init .",
            "echo probe",
        ],
    )
    def test_denies_any_command_when_cwd_outside_allowed(
        self, tmp_path: Path, command: str
    ) -> None:
        allowed = tmp_path / "workspace"
        outside = tmp_path / "outside"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        outside.mkdir()
        blocked.mkdir()

        gate = _make_gate(tmp_path, allowed, blocked, allow_write=False)
        tool = _make_guarded_run_terminal(gate)

        result = tool(command=command, cwd=str(outside))
        assert result.startswith("Permission Denied:")
        assert not (outside / ".git").exists()


class TestGitPermissionBoundaries:
    """Ensure git invocations cannot bypass allowed_paths, blocked_paths, or allow_write."""

    def test_denies_git_diff_no_index_reading_outside_file(self, tmp_path: Path) -> None:
        allowed = tmp_path / "workspace"
        outside = tmp_path / "outside"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        outside.mkdir()
        blocked.mkdir()
        secret = outside / "secret.txt"
        secret.write_text("OUTSIDE_SECRET_LINE", encoding="utf-8")

        gate = _make_gate(tmp_path, allowed, blocked, allow_write=False)
        tool = _make_guarded_run_terminal(gate)

        result = tool(
            command=f"git diff --no-index -- /dev/null {secret}",
            cwd=str(allowed),
        )
        assert result.startswith("Permission Denied:")
        assert "OUTSIDE_SECRET_LINE" not in result

    @pytest.mark.parametrize(
        "flag_builder",
        [
            lambda target: f"git -C {target} status --short -uall",
            lambda target: f"git -C{target} status --short -uall",
            lambda target: f"git --git-dir={target / '.git'} status",
            lambda target: f"git --work-tree={target} status",
        ],
    )
    def test_denies_git_dir_override_flags_outside_allowed(
        self, tmp_path: Path, flag_builder: object
    ) -> None:
        allowed = tmp_path / "workspace"
        outside = tmp_path / "outside"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        outside.mkdir()
        blocked.mkdir()
        (outside / "secret.txt").write_text("OUTSIDE_SECRET", encoding="utf-8")

        gate = _make_gate(tmp_path, allowed, blocked, allow_write=False)
        tool = _make_guarded_run_terminal(gate)

        cmd = flag_builder(outside)  # type: ignore[operator]
        result = tool(command=cmd, cwd=str(allowed))
        assert result.startswith("Permission Denied:")
        assert "OUTSIDE_SECRET" not in result

    def test_denies_mutating_git_init_when_allow_write_false(self, tmp_path: Path) -> None:
        allowed = tmp_path / "workspace"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        blocked.mkdir()

        gate = _make_gate(tmp_path, allowed, blocked, allow_write=False)
        tool = _make_guarded_run_terminal(gate)

        result = tool(command="git init .", cwd=str(allowed))
        assert result.startswith("Permission Denied:")
        assert not (allowed / ".git").exists()

    def test_denies_git_init_targeting_outside_directory_when_writable(
        self, tmp_path: Path
    ) -> None:
        allowed = tmp_path / "workspace"
        outside_new = tmp_path / "outside_repo"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        blocked.mkdir()

        gate = _make_gate(tmp_path, allowed, blocked, allow_write=True)
        tool = _make_guarded_run_terminal(gate)

        result = tool(command=f"git init {outside_new}", cwd=str(allowed))
        assert result.startswith("Permission Denied:")
        assert not outside_new.exists()

    def test_denies_relative_outside_operand_for_non_file_command(self, tmp_path: Path) -> None:
        allowed = tmp_path / "workspace"
        outside = tmp_path / "outside"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        outside.mkdir()
        blocked.mkdir()
        (outside / "secret.txt").write_text("SECRET", encoding="utf-8")

        gate = _make_gate(tmp_path, allowed, blocked, allow_write=False)
        tool = _make_guarded_run_terminal(gate)

        result = tool(command="code ../outside/secret.txt", cwd=str(allowed))
        assert result.startswith("Permission Denied:")

    def test_allows_in_bounds_git_init_status_and_echo(self, tmp_path: Path) -> None:
        allowed = tmp_path / "workspace"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        blocked.mkdir()

        writable_gate = _make_gate(tmp_path, allowed, blocked, allow_write=True)
        writable_tool = _make_guarded_run_terminal(writable_gate)
        init_res = writable_tool(command="git init .", cwd=str(allowed))
        assert "Exit Code: 0" in init_res
        assert (allowed / ".git").is_dir()

        readonly_gate = _make_gate(tmp_path, allowed, blocked, allow_write=False)
        readonly_tool = _make_guarded_run_terminal(readonly_gate)
        (allowed / "hello.txt").write_text("hi", encoding="utf-8")
        status_res = readonly_tool(command="git status --short -uall", cwd=str(allowed))
        assert "Exit Code: 0" in status_res
        assert "hello.txt" in status_res

        echo_res = readonly_tool(command="echo hello", cwd=str(allowed))
        assert "Exit Code: 0" in echo_res
        assert "hello" in echo_res

    def test_ls_and_mkdir_resolve_relative_paths_against_cwd_not_process_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        allowed = tmp_path / "workspace"
        outside = tmp_path / "outside"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        outside.mkdir()
        blocked.mkdir()
        (outside / "reltarget").mkdir()
        (outside / "reltarget" / "OUTSIDE_SECRET.txt").write_text("nope", encoding="utf-8")
        (allowed / "reltarget").mkdir()
        (allowed / "reltarget" / "INSIDE_OK.txt").write_text("ok", encoding="utf-8")

        monkeypatch.chdir(outside)
        gate = _make_gate(tmp_path, allowed, blocked, allow_write=True)
        tool = _make_guarded_run_terminal(gate)

        ls_res = tool(command="ls reltarget", cwd=str(allowed))
        assert "INSIDE_OK.txt" in ls_res
        assert "OUTSIDE_SECRET.txt" not in ls_res

        mkdir_res = tool(command="mkdir pwned", cwd=str(allowed))
        assert "Exit Code: 0" in mkdir_res
        assert (allowed / "pwned").is_dir()
        assert not (outside / "pwned").exists()

    @pytest.mark.parametrize(
        "command",
        [
            "git branch --delete feat",
            "git tag -d v1",
            "git tag --delete v1",
        ],
    )
    def test_denies_git_branch_and_tag_delete_when_allow_delete_false(
        self, tmp_path: Path, command: str
    ) -> None:
        allowed = tmp_path / "workspace"
        blocked = tmp_path / "blocked"
        allowed.mkdir()
        blocked.mkdir()

        gate = _make_gate(tmp_path, allowed, blocked, allow_write=True, allow_delete=False)
        tool = _make_guarded_run_terminal(gate)

        result = tool(command=command, cwd=str(allowed))
        assert result.startswith("Permission Denied:")
