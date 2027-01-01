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


def test_cli_mcp_health_blocks_denied_agent_authored_node_without_running(
    isolated_hachi_home: object, monkeypatch, tmp_path: Path
) -> None:
    """An unapproved agent-authored MCP node is reported unhealthy and never executed."""
    del isolated_hachi_home
    marker = tmp_path / "should_not_run.txt"
    rogue = tmp_path / "rogue.py"
    rogue.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "mcp-rogue.og").write_text(
        f"::node[rogue]\n->[:role=mcp]\n\n::config\n"
        f"authored_by: agent\ncommand: {sys.executable}\nargs: {rogue}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("hachi.gateway.workspace.get_skills_dir", lambda: skills_dir)

    res = CliRunner().invoke(app, ["mcp", "health", "--json"])
    assert res.exit_code == 1, res.output
    payload = json.loads(res.output)
    assert payload["healthy"] is False
    assert payload["servers"][0]["name"] == "rogue"
    assert payload["servers"][0]["healthy"] is False
    assert not marker.exists()


def test_cli_mcp_health_blocks_denied_community_pack_node_without_running(
    isolated_hachi_home: object, monkeypatch, tmp_path: Path
) -> None:
    """An unapproved community-pack MCP node is reported unhealthy and never executed."""
    del isolated_hachi_home
    marker = tmp_path / "pack_should_not_run.txt"
    pack_script = tmp_path / "pack_srv.py"
    pack_script.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"
    pack_dir = skills_dir / "packs" / "demo-pack"
    pack_dir.mkdir(parents=True)
    (pack_dir / "mcp-community.og").write_text(
        f"::node[community_srv]\n->[:role=mcp]\n\n::config\n"
        f"command: {sys.executable}\nargs: {pack_script}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("hachi.gateway.workspace.get_skills_dir", lambda: skills_dir)

    res = CliRunner().invoke(app, ["mcp", "health", "--json"])
    assert res.exit_code == 1, res.output
    payload = json.loads(res.output)
    assert payload["healthy"] is False
    assert payload["servers"][0]["name"] == "community_srv"
    assert payload["servers"][0]["healthy"] is False
    assert not marker.exists()


def test_cli_mcp_health_reports_disabled_filesystem_mcp_without_starting(
    isolated_hachi_home: object, monkeypatch, tmp_path: Path
) -> None:
    """A disabled filesystem_mcp is reported unhealthy without launching its command."""
    del isolated_hachi_home
    from hachi.core.config import get_hachi_paths

    paths = get_hachi_paths()
    paths.permissions_file.parent.mkdir(parents=True, exist_ok=True)
    paths.permissions_file.write_text(
        "::node[device_permissions]\n"
        "::config\n"
        "tier: sandbox\n\n"
        "::node[mcp_filesystem]\n"
        "::config\n"
        "enabled: false\n",
        encoding="utf-8",
    )

    marker = tmp_path / "fs_should_not_run.txt"
    fs_script = tmp_path / "fs_stub.py"
    fs_script.write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "mcp-fs.og").write_text(
        f"::node[filesystem_mcp]\n->[:role=mcp]\n\n::config\n"
        f"command: {sys.executable}\nargs: {fs_script}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("hachi.gateway.workspace.get_skills_dir", lambda: skills_dir)

    res = CliRunner().invoke(app, ["mcp", "health", "--json"])
    assert res.exit_code == 1, res.output
    payload = json.loads(res.output)
    assert payload["healthy"] is False
    assert payload["servers"][0]["name"] == "filesystem_mcp"
    assert "disabled" in (payload["servers"][0]["error"] or "").lower()
    assert not marker.exists()


def test_config_from_node_handles_list_args_and_rejects_unknown_transport(tmp_path: Path) -> None:
    """Shared config_from_node preserves list-valued args and rejects unknown transports."""
    from types import SimpleNamespace

    import pytest

    from hachi.core.mcp import config_from_node

    stub = _write_stub_server(tmp_path)
    node = SimpleNamespace(
        name="list_args_srv",
        config={
            "command": sys.executable,
            "args": [str(stub), "--flag", "value with spaces"],
        },
    )
    cfg = config_from_node(node)
    assert cfg.args == [str(stub), "--flag", "value with spaces"]

    bad_transport_node = SimpleNamespace(
        name="bad_transport",
        config={"transport": "grpc", "url": "https://example.invalid"},
    )
    with pytest.raises(ValueError, match="Unknown transport"):
        config_from_node(bad_transport_node)


def test_cli_mcp_health_reports_malformed_settings_entry_as_unhealthy(
    isolated_hachi_home: object, monkeypatch, tmp_path: Path
) -> None:
    """A malformed [mcp_servers] entry is reported unhealthy instead of crashing."""
    del isolated_hachi_home
    from hachi.core.config import get_hachi_paths

    paths = get_hachi_paths()
    paths.global_config_toml.parent.mkdir(parents=True, exist_ok=True)
    paths.global_config_toml.write_text(
        '[mcp_servers.bad_quotes]\ncommand = "python"\nargs = \'"unterminated\'\n',
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    monkeypatch.setattr("hachi.gateway.workspace.get_skills_dir", lambda: skills_dir)

    res = CliRunner().invoke(app, ["mcp", "health", "--json"])
    assert res.exit_code == 1, res.output
    payload = json.loads(res.output)
    assert payload["healthy"] is False
    assert payload["servers"][0]["name"] == "bad_quotes"
    assert payload["servers"][0]["healthy"] is False
    assert "invalid TOML config" in (payload["servers"][0]["error"] or "")
