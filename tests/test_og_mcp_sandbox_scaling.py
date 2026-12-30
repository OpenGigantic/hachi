"""Tests for skill search top_k/qualified_id, MCP health checks, and bounded container output."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import patch

from hachi.core.mcp import MCPHealthStatus, MCPManager
from hachi.core.security._sandbox import _MAX_SANDBOX_OUTPUT_CHARS, ContainerSandboxExecutor
from hachi.og_engine.engine import SkillEngine

if TYPE_CHECKING:
    from pathlib import Path


def test_skill_search_supports_top_k_and_always_includes_qualified_id(tmp_path: Path) -> None:
    """SkillEngine.search honors top_k and includes qualified_id even for unique names."""
    skill_file = tmp_path / "ops.og"
    skill_file.write_text(
        "::node[deploy_web]\n::role skill\n::keywords deploy web server\n::dense\nDeploy web.\n\n"
        "::node[deploy_api]\n::role skill\n::keywords deploy api server\n::dense\nDeploy API.\n\n"
        "::node[deploy_db]\n::role skill\n::keywords deploy db server\n::dense\nDeploy DB.\n",
        encoding="utf-8",
    )
    engine = SkillEngine()
    engine.load_directory(tmp_path)

    all_hits = engine.search("deploy server")
    assert len(all_hits) == 3
    for hit in all_hits:
        assert hit["qualified_id"].startswith("ops:")
        assert hit["name"] in {"deploy_web", "deploy_api", "deploy_db"}

    top_two = engine.search("deploy server", top_k=2)
    assert len(top_two) == 2
    assert [h["qualified_id"] for h in top_two] == [h["qualified_id"] for h in all_hits[:2]]
    assert engine.search("deploy server", top_k=0) == []


def test_mcp_manager_health_check_reports_healthy_and_failing_servers() -> None:
    """MCPManager.health_check probes active servers via ping and isolates failures."""

    class _HealthyServer:
        def _send_request(self, method: str, params: dict[str, object]) -> dict[str, object]:
            assert method == "ping"
            assert params == {}
            return {}

    class _BrokenServer:
        def _send_request(self, _method: str, _params: dict[str, object]) -> dict[str, object]:
            raise RuntimeError("broken pipe")

    manager = MCPManager()
    manager._servers["alpha"] = _HealthyServer()  # type: ignore[assignment]
    manager._servers["beta"] = _BrokenServer()  # type: ignore[assignment]

    statuses = manager.health_check()
    assert len(statuses) == 2
    assert all(isinstance(s, MCPHealthStatus) for s in statuses)
    by_name = {s.server: s for s in statuses}
    assert by_name["alpha"].healthy is True
    assert by_name["alpha"].error == ""
    assert by_name["beta"].healthy is False
    assert "broken pipe" in by_name["beta"].error


def test_container_sandbox_caps_runaway_stdout_and_stderr(tmp_path: Path) -> None:
    """ContainerSandboxExecutor truncates stdout and stderr above 64 KiB."""
    with patch("shutil.which", return_value="/usr/bin/docker"):
        executor = ContainerSandboxExecutor(sandbox_root=str(tmp_path))

    huge_out = "A" * (_MAX_SANDBOX_OUTPUT_CHARS + 500)
    huge_err = "E" * (_MAX_SANDBOX_OUTPUT_CHARS + 250)
    completed = subprocess.CompletedProcess(
        args=["docker"], returncode=0, stdout=huge_out, stderr=huge_err
    )
    with patch("subprocess.run", return_value=completed):
        result = executor.execute("print('ok')")

    assert result.success is True
    assert "truncated 500 chars" in result.stdout
    assert "truncated 250 chars" in result.stderr
    assert len(result.stdout) < len(huge_out)
    assert len(result.stderr) < len(huge_err)
