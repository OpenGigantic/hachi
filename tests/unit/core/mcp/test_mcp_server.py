"""Unit tests for ``HachiMCPServer`` and ``LocalHachiMCPBackend`` (``hachi mcp serve``)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from hachi.cli.mcp_server_backend import LocalHachiMCPBackend
from hachi.core.mcp import MCP_PROTOCOL_VERSION, HachiMCPServer
from hachi.core.runtime.state import RunState, RunStatus
from hachi.core.runtime.store import RunStateStore


class _FakeBackend:
    def __init__(self) -> None:
        self.invoked: list[tuple[str, str]] = []

    def list_skills(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        items = [
            {"name": "github", "role": "skill", "summary": "Manage GitHub PRs"},
            {"name": "research", "role": "skill", "summary": "Web research brief"},
        ]
        if query:
            items = [
                i
                for i in items
                if query.lower() in i["name"] or query.lower() in i["summary"].lower()
            ]
        return items[:limit]

    def read_skill(self, skill_id: str) -> str | None:
        if skill_id == "github":
            return "# github\nReview PRs and check CI status."
        return None

    def search_memory(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        secret = "sk" + "-ant-api03-" + ("A" * 48)
        return [{"text": f"Matched {query} with leaked {secret}", "score": 0.9}][:limit]

    def list_runs(self, limit: int = 20, status: str | None = None) -> list[dict[str, Any]]:
        runs = [
            {"run_id": "run-1", "session_id": "sess-1", "status": "waiting"},
            {"run_id": "run-2", "session_id": "sess-2", "status": "completed"},
        ]
        if status:
            runs = [r for r in runs if r["status"] == status]
        return runs[:limit]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        if run_id == "run-1":
            return {"run_id": "run-1", "session_id": "sess-1", "status": "waiting"}
        return None

    def invoke_skill(self, skill_id: str, prompt: str) -> str:
        self.invoked.append((skill_id, prompt))
        return f"Executed {skill_id}: {prompt}"


def _rpc(
    server: HachiMCPServer, method: str, params: dict[str, Any] | None = None, req_id: int = 1
) -> dict[str, Any]:
    raw = server.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
    )
    assert raw is not None
    return json.loads(raw)


def test_mcp_server_initialize_tools_resources_prompts_and_redaction() -> None:
    backend = _FakeBackend()
    server = HachiMCPServer(backend, allow_invoke=False)

    # Notification returns None.
    assert (
        server.handle_message(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        is None
    )

    init = _rpc(server, "initialize")
    assert init["result"]["protocolVersion"] == MCP_PROTOCOL_VERSION
    assert init["result"]["serverInfo"]["name"] == "hachi"

    assert _rpc(server, "ping")["result"] == {}

    # Read-only default hides hachi_invoke_skill.
    tools = _rpc(server, "tools/list")["result"]["tools"]
    tool_names = [t["name"] for t in tools]
    assert "hachi_search_skills" in tool_names
    assert "hachi_search_memory" in tool_names
    assert "hachi_invoke_skill" not in tool_names

    # Calling hachi_invoke_skill while disabled returns isError=True.
    denied = _rpc(
        server,
        "tools/call",
        {"name": "hachi_invoke_skill", "arguments": {"skill_id": "github", "prompt": "hi"}},
    )
    assert denied["result"]["isError"] is True

    # Memory search redacts accidental secret values.
    mem = _rpc(
        server,
        "tools/call",
        {"name": "hachi_search_memory", "arguments": {"query": "tokens", "limit": 5}},
    )
    assert mem["result"]["isError"] is False
    mem_text = mem["result"]["content"][0]["text"]
    assert ("sk" + "-ant-api03-") not in mem_text
    assert "REDACTED" in mem_text

    # Resources list + read.
    res_list = _rpc(server, "resources/list")["result"]["resources"]
    uris = {r["uri"] for r in res_list}
    assert "hachi://skills/github" in uris
    assert "hachi://runs/run-1" in uris

    skill_res = _rpc(server, "resources/read", {"uri": "hachi://skills/github"})
    assert "Review PRs" in skill_res["result"]["contents"][0]["text"]

    # Prompts list + get.
    prompts = _rpc(server, "prompts/list")["result"]["prompts"]
    assert prompts[0]["name"] == "hachi_skill_brief"
    prompt_get = _rpc(
        server,
        "prompts/get",
        {"name": "hachi_skill_brief", "arguments": {"skill_id": "github", "goal": "Check CI"}},
    )
    assert "Check CI" in prompt_get["result"]["messages"][0]["content"]["text"]


def test_mcp_server_stdio_loop_and_invoke_opt_in() -> None:
    backend = _FakeBackend()
    server = HachiMCPServer(backend, allow_invoke=True)

    stdin = io.StringIO(
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "hachi_invoke_skill",
                            "arguments": {"skill_id": "github", "prompt": "List PRs"},
                        },
                    }
                ),
                "not valid json",
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "unknown/method", "params": {}}),
            ]
        )
        + "\n"
    )
    stdout = io.StringIO()
    server.serve_stdio(stdin=stdin, stdout=stdout)

    lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(lines) == 4
    assert any(t["name"] == "hachi_invoke_skill" for t in lines[0]["result"]["tools"])
    assert lines[1]["result"]["content"][0]["text"] == "Executed github: List PRs"
    assert backend.invoked == [("github", "List PRs")]
    assert lines[2]["error"]["code"] == -32700
    assert lines[3]["error"]["code"] == -32601


def test_local_backend_reads_public_skills_and_durable_runs(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "deploy.og").write_text(
        "::node[deploy_helper]\n->[:role=skill]\n->[:keywords=deploy, release]\n\n"
        "::dense\nDeploy services safely.\n",
        encoding="utf-8",
    )
    (skills_dir / "private.og").write_text(
        "::node[internal_brain]\n->[:role=skill]\n->[:scope=orchestrator]\n\n"
        "::dense\nOrchestrator private instructions.\n",
        encoding="utf-8",
    )

    runs_db = tmp_path / "runs.db"
    store = RunStateStore(db_path=runs_db)
    try:
        store.upsert(
            RunState(
                run_id="run-local-1",
                session_id="sess-local-1",
                status=RunStatus.WAITING,
                payload={"reason": "awaiting approval"},
                updated_at="2026-01-01T00:00:00Z",
            )
        )
    finally:
        store.close()

    backend = LocalHachiMCPBackend(skills_dir=skills_dir, runs_db_path=runs_db)
    skills = backend.list_skills()
    names = [s["name"] for s in skills]
    assert "deploy_helper" in names
    # Orchestrator-scoped nodes are never leaked to external MCP clients.
    assert "internal_brain" not in names
    assert backend.read_skill("internal_brain") is None
    assert "Deploy services safely." in (backend.read_skill("deploy_helper") or "")

    runs = backend.list_runs(status="waiting")
    assert len(runs) == 1
    assert runs[0]["run_id"] == "run-local-1"
    single = backend.get_run("run-local-1")
    assert single is not None
    assert single["status"] == "waiting"
