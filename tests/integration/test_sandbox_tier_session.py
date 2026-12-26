"""BB-1358: in the sandbox tier, a session runs only the tools that change nothing.

Each test boots a real session on the permissions file that a sandbox user already has.
The network is off, so a tool that gets past the tier fails to send instead of sending.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.config import HachiPaths, get_hachi_paths
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionDecision, PermissionRequest
from hachi.core.storage import CheckpointManager
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.integrations.registry import NATIVE_INTEGRATIONS
from hachi.integrations.rest_adapter import UniversalRestAdapter
from hachi.og_engine.parser import OGNode
from hachi.tools.delegation_tools import _build_scoped_registry

_EXISTING_FILE = Path(__file__).parents[1] / "fixtures" / "permissions" / "existing-sandbox.og"

# One call for each kind of tool that changes the computer, Hachi's setup, or something outside.
_CHANGES: dict[str, dict[str, Any]] = {
    "write_file": {"path": "{allowed}/new.txt", "content": "x"},
    "rollback_changes": {"path": "{allowed}/note.txt"},
    "generate_presentation": {
        "title": "x",
        "slides": [{"title": "x", "bullets": ["y"]}],
        "output_path": "{allowed}/new.pptx",
    },
    "write_word_document": {
        "path": "{allowed}/new.docx",
        "content": [{"type": "paragraph", "text": "x"}],
    },
    "write_excel_workbook": {
        "path": "{allowed}/new.xlsx",
        "sheets": [{"name": "x", "rows": [["y"]]}],
    },
    "attach_file": {"path": "{allowed}/note.txt"},
    "speak_text": {"text": "x", "path": "{allowed}/new.mp3"},
    "browser_screenshot": {"path": "{allowed}/new.png"},
    "run_shell_script": {"script": "touch {allowed}/new"},
    "save_skill": {"name": "planted", "keywords": ["x"], "dense": "x"},
    "set_agent_config": {"key": "agent.name", "value": "Renamed"},
    "add_mcp_server": {"name": "extra", "command": "npx", "args": "-y extra"},
    "remove_mcp_server": {"name": "extra"},
    "create_schedule": {"name": "x", "task": "x", "kind": "interval", "interval_seconds": 3600},
    "cancel_schedule": {"schedule_id": "x"},
    "delete_schedule": {"schedule_id": "x"},
    "send_slack_message": {"channel": "x", "text": "x"},
    "send_discord_message": {"channel": "1", "content": "x"},
    "send_telegram_message": {"chat_id": "1", "text": "x"},
    "send_whatsapp_message": {"to": "1", "text": "x"},
    "send_email_digest": {"subject": "x", "body": "x"},
    "buffer_notification": {"message": "x"},
    "flush_notification_digest": {},
}


@dataclass
class _Sandbox:
    """A booted sandbox session, its one allowed folder, and what a person was asked."""

    session: AgentSession
    allowed: Path
    paths: HachiPaths
    asked: list[PermissionRequest] = field(default_factory=list)

    @property
    def registry(self) -> ToolRegistry:
        registry: ToolRegistry = self.session.loop.registry
        return registry

    def call(self, tool: str, tool_input: dict[str, Any]) -> str:
        return _call(self.registry, tool, _filled(tool_input, self.allowed))


def _filled(tool_input: dict[str, Any], allowed: Path) -> dict[str, Any]:
    return {
        key: value.replace("{allowed}", str(allowed)) if isinstance(value, str) else value
        for key, value in tool_input.items()
    }


def _call(registry: ToolRegistry, tool: str, tool_input: dict[str, Any]) -> str:
    try:
        return str(registry.execute(ToolCall(id="1", name=tool, input=tool_input)))
    except Exception as exc:  # noqa: BLE001 - the loop reports a tool's exception too
        return f"{type(exc).__name__}: {exc}"


def _snapshot(*folders: Path) -> dict[str, bytes]:
    files = (path for folder in folders for path in folder.rglob("*") if path.is_file())
    return {str(path): path.read_bytes() for path in files}


@pytest.fixture
def sandbox(
    isolated_hachi_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[_Sandbox]:
    def offline(*_args: object) -> None:
        raise OSError("this test has no network")

    monkeypatch.setattr(socket.socket, "connect", offline)
    for name in ("SLACK_BOT_TOKEN", "DISCORD_BOT_TOKEN", "TELEGRAM_BOT_TOKEN"):
        monkeypatch.setenv(name, "not-a-real-token")
    allowed, blocked = tmp_path / "allowed", tmp_path / "blocked"
    for folder in (allowed, blocked):
        folder.mkdir()
    paths = get_hachi_paths()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.global_config_toml.write_text(
        '[memory]\nbackend = "fts5_only"\n\n[permissions]\ntier = "sandbox"\n', encoding="utf-8"
    )
    text = _EXISTING_FILE.read_text(encoding="utf-8")
    paths.permissions_file.write_text(
        text.format(allowed=allowed, blocked=blocked), encoding="utf-8"
    )
    asked: list[PermissionRequest] = []

    def approve(request: PermissionRequest) -> PermissionDecision:
        asked.append(request)
        return PermissionDecision(action="approve")

    session = boot_agent(on_permission_request=approve)
    try:
        yield _Sandbox(session, allowed, paths, asked)
    finally:
        session.shutdown()


def test_no_tool_changes_anything_even_when_a_person_would_approve(sandbox: _Sandbox) -> None:
    note = sandbox.allowed / "note.txt"
    note.write_text("before", encoding="utf-8")
    CheckpointManager(sandbox.paths.checkpoints_dir).snapshot(note)
    note.write_text("after", encoding="utf-8")
    folders = (sandbox.allowed, sandbox.paths.config_dir, sandbox.paths.skills_dir)
    before = _snapshot(*folders)

    results = {tool: sandbox.call(tool, tool_input) for tool, tool_input in _CHANGES.items()}

    ran = {tool: result[:120] for tool, result in results.items() if "read-only" not in result}
    assert ran == {}
    assert _snapshot(*folders) == before
    assert not sandbox.paths.schedules_file.exists()
    assert sandbox.asked == []


def test_reading_searching_and_remembering_still_work(sandbox: _Sandbox) -> None:
    (sandbox.allowed / "note.txt").write_text("the note", encoding="utf-8")
    fact = "The user prefers Neovim as their code editor."

    assert "the note" in sandbox.call("read_file", {"path": "{allowed}/note.txt"})
    for tool in ("list_schedules", "list_attachments", "get_agent_config", "list_mcp_servers"):
        assert "read-only" not in sandbox.call(tool, {})
    assert "read-only" not in sandbox.call("search_skills", {"query": "weather"})
    assert "read-only" not in sandbox.call("core_save_memory", {"facts": [{"content": fact}]})
    assert "Neovim" in sandbox.call("core_search_memory", {"query": "code editor"})


def test_a_native_integration_only_reads(sandbox: _Sandbox) -> None:
    reading = ("_list_", "_get_", "_read_", "_search_", "_find_", "_query_", "_plan_")
    other_tools = set(sandbox.registry._tools)
    for descriptor in NATIVE_INTEGRATIONS:
        for service in descriptor.services(None):
            service.register_tools(sandbox.registry)
    names = set(sandbox.registry._tools) - other_tools

    refused = {name for name in names if "read-only" in _call(sandbox.registry, name, {})}

    assert len(names) > 80
    assert refused == {name for name in names if not any(verb in name for verb in reading)}


def test_a_tool_that_arrives_later_is_refused(sandbox: _Sandbox) -> None:
    ran: list[str] = []
    schema = {"name": "files_move_file", "description": "x", "input_schema": {"type": "object"}}

    sandbox.registry.register(schema, lambda: ran.append("moved"))
    result = sandbox.call("files_move_file", {})

    assert ran == []
    assert "read-only" in result


def test_a_sub_agent_has_the_same_limit(sandbox: _Sandbox) -> None:
    scoped = _build_scoped_registry(
        sandbox.registry, skill_engine=sandbox.session.skill_engine, sub_agent_role="coder"
    )

    results = [
        _call(scoped, tool, _filled(_CHANGES[tool], sandbox.allowed))
        for tool in ("write_file", "run_shell_script")
    ]

    assert ["read-only" in result for result in results] == [True, True]
    assert _snapshot(sandbox.allowed) == {}
    assert not sandbox.paths.schedules_file.exists()


def test_a_rest_tool_runs_only_when_its_method_reads(
    sandbox: _Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setenv("HACHI_REST_ALLOW_PRIVATE", "true")
    monkeypatch.setattr("hachi.integrations.rest_adapter.httpx.Client", client)
    # The last two names belong to tools of Hachi, which a skill can't replace.
    methods = {"get_item": "GET", "add_item": "POST", "list_skills": "POST", "notify_user": "PUT"}
    endpoint = "http://127.0.0.1/items"
    api_defs = {name: {"endpoint": endpoint, "method": method} for name, method in methods.items()}
    adapter = UniversalRestAdapter(sandbox.registry, allowed_hosts=["127.0.0.1"])
    adapter.register_node_apis(OGNode(name="demo", role="skill", api_defs=api_defs))

    refused = [name for name in methods if "read-only" in sandbox.call(name, {})]

    assert refused == ["add_item"]
    assert sent == ["GET"]
