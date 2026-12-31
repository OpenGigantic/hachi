"""End-to-end tests for MCPManager.health_check and `hachi mcp health`."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.mcp import MCPHealthStatus, MCPManager, MCPServerConfig

_STUB_SERVER_CODE = """\
import json
import sys

fail_ping = "--fail-ping" in sys.argv

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    if req_id is None:
        continue
    if method == "initialize":
        reply = {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "stub-mcp", "version": "1.0.0"},
            },
        }
    elif method == "tools/list":
        reply = {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": [
                    {
                        "name": "echo",
                        "description": "Echo text",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                ]
            },
        }
    elif method == "ping":
        if fail_ping:
            reply = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": "server overloaded"},
            }
        else:
            reply = {"jsonrpc": "2.0", "id": req_id, "result": {}}
    else:
        reply = {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": "Method not found"},
        }
    sys.stdout.write(json.dumps(reply) + "\\n")
    sys.stdout.flush()
"""


def _write_stub_server(tmp_path: Path) -> Path:
    script = tmp_path / "stub_mcp_server.py"
    script.write_text(_STUB_SERVER_CODE, encoding="utf-8")
    return script


def test_manager_health_check_over_public_stdio_connection(tmp_path: Path) -> None:
    """Connect through MCPManager.setup_from_config and probe with health_check()."""
    stub = _write_stub_server(tmp_path)
    manager = MCPManager()
    try:
        started = manager.setup_from_config(
            MCPServerConfig(
                name="echo",
                transport="stdio",
                command=sys.executable,
                args=[str(stub)],
                boot_timeout_seconds=5.0,
                request_timeout_seconds=5.0,
            )
        )
        assert started is True
        statuses = manager.health_check()
        assert len(statuses) == 1
        status = statuses[0]
        assert isinstance(status, MCPHealthStatus)
        assert status.name == "echo"
        assert status.healthy is True
        assert status.transport == "stdio"
        assert status.tool_count == 1
        assert status.latency_ms >= 0.0
        assert status.error is None
    finally:
        manager.shutdown()


def test_manager_health_check_reports_ping_error_and_boot_failure(tmp_path: Path) -> None:
    """Unhealthy ping replies and failed boots both surface as healthy=False."""
    stub = _write_stub_server(tmp_path)
    manager = MCPManager()
    try:
        assert manager.setup_from_config(
            MCPServerConfig(
                name="flaky",
                transport="stdio",
                command=sys.executable,
                args=[str(stub), "--fail-ping"],
                boot_timeout_seconds=5.0,
                request_timeout_seconds=5.0,
            )
        )
        assert not manager.setup_from_config(
            MCPServerConfig(
                name="broken",
                transport="stdio",
                command="__definitely_missing_hachi_mcp_bin__",
                args=[],
                boot_timeout_seconds=2.0,
                request_timeout_seconds=2.0,
            )
        )
        by_name = {s.name: s for s in manager.health_check()}
        assert by_name["flaky"].healthy is False
        assert "overloaded" in (by_name["flaky"].error or "")
        assert by_name["broken"].healthy is False
        assert by_name["broken"].error
    finally:
        manager.shutdown()


def test_cli_mcp_health_json_reports_healthy_and_unhealthy_servers(
    isolated_hachi_home: object, monkeypatch, tmp_path: Path
) -> None:
    """`hachi mcp health --json` exits 0 for healthy servers and 1 when a ping fails."""
    del isolated_hachi_home
    stub = _write_stub_server(tmp_path)
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "mcp-echo.og").write_text(
        f"::node[echo]\n->[:role=mcp]\n\n::config\ncommand: {sys.executable}\nargs: {stub}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("hachi.gateway.workspace.get_skills_dir", lambda: skills_dir)

    runner = CliRunner()
    ok_res = runner.invoke(app, ["mcp", "health", "--json"])
    assert ok_res.exit_code == 0, ok_res.output
    ok_payload = json.loads(ok_res.output)
    assert ok_payload["healthy"] is True
    assert ok_payload["servers"][0]["name"] == "echo"
    assert ok_payload["servers"][0]["tool_count"] == 1

    # Switch the node to fail ping and confirm non-zero exit code.
    (skills_dir / "mcp-echo.og").write_text(
        f"::node[echo]\n->[:role=mcp]\n\n::config\n"
        f"command: {sys.executable}\nargs: {stub} --fail-ping\n",
        encoding="utf-8",
    )
    bad_res = runner.invoke(app, ["mcp", "health", "--server", "echo", "--json"])
    assert bad_res.exit_code == 1, bad_res.output
    bad_payload = json.loads(bad_res.output)
    assert bad_payload["healthy"] is False
    assert "overloaded" in (bad_payload["servers"][0]["error"] or "")
