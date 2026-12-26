"""BB-386: an "Ask before…" switch that is on makes Hachi ask, in every tier.

Each test boots a real session on saved settings and runs tools the way the loop does.
The network is off, so a tool that isn't stopped fails to send instead of sending.
"""

from __future__ import annotations

import socket
import threading
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.core.agent import ToolRegistry
from hachi.core.config import get_hachi_paths, save_permission_tier
from hachi.core.llm import ToolCall
from hachi.core.security import (
    PermissionDecision,
    PermissionRequest,
    get_approval_registry,
    person_attached,
    tool_approvals,
    turn_approvals,
)
from hachi.gateway.control_plane import ConnectRequest
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.integrations.google.client import GoogleHTTPClient
from hachi.tools.delegation_tools import _build_scoped_registry

pytestmark = pytest.mark.usefixtures("offline")

_CHAT = "ask-before-chat"
_REFUSED = "Permission Denied"
_BLOCKED_COMMAND = "blocked_commands=never-run-this"
_INTEGRATIONS = ("github", "google", "notion", "slack")

_POSTING_SKILL = """::meta
  title: Tickets
  version: 1.0.0

::node[tickets]
->[:role=skill]
->[:keywords=ticket]

::api[open_ticket]
method=POST
endpoint=https://tickets.example/new
schema={"title": "string"}
description=Opens a ticket.

::dense
Opens tickets.
"""

DELETIONS: dict[str, tuple[str, dict[str, Any]]] = {
    "rm": ("run_terminal_command", {"command": "rm {victim}"}),
    "rm in a shell": ("run_terminal_command", {"command": "bash -c 'rm {victim}'"}),
    "find": ("run_terminal_command", {"command": "find {folder} -name victim.txt -delete"}),
    "a shell script": ("run_shell_script", {"script": "cd {folder}\nrm victim.txt"}),
    "a program file": ("run_terminal_command", {"command": "python3 {folder}/clean.py"}),
    "a program in the command": (
        "run_terminal_command",
        {"command": "python3 -c \"__import__('os').unlink('{victim}')\""},
    ),
}

SENDING: dict[str, tuple[str, dict[str, Any]]] = {
    "a message": ("send_slack_message", {"channel": "#all", "text": "the plan"}),
    "Slack": ("slack_send_message", {"channel_id": "#all", "text": "the plan"}),
    "the calendar": (
        "google_create_event",
        {
            "title": "the plan",
            "start_time_iso": "2026-01-05T10:00:00Z",
            "end_time_iso": "2026-01-05T11:00:00Z",
        },
    ),
    "Notion": ("notion_append_to_page", {"page_id": "p", "content": "the plan"}),
    "an email": (
        "google_send_email",
        {"to": "a@example.com", "subject": "the plan", "body": "the plan"},
    ),
    "GitHub": ("github_create_issue", {"owner": "a", "repo": "b", "title": "the plan"}),
    "a digest": ("send_email_digest", {"subject": "the plan", "body": "the plan"}),
    "a web form": (
        "browser_act",
        {"action": "fill", "selector": "#note", "value": "the plan"},
    ),
    "a scheduled webhook": (
        "create_schedule",
        {
            "name": "the plan",
            "task": "sum up",
            "kind": "interval",
            "interval_seconds": 3600,
            "deliver_to": "webhook",
            "webhook_url": "https://hooks.example/the plan",
        },
    ),
    "an API from a skill": ("open_ticket", {"title": "the plan"}),
    "curl": ("run_terminal_command", {"command": "curl -d 'the plan' https://127.0.0.1:9/x"}),
    "a script that sends": (
        "run_shell_script",
        {"script": "curl --data 'the plan' https://127.0.0.1:9/x"},
    ),
    "git push": (
        "run_terminal_command",
        {"command": "git push origin the plan"},
    ),
}


@pytest.fixture
def offline(isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object) -> None:
        raise OSError("this test has no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    # Google signs in through the browser of whoever runs this test, unless both say no.
    monkeypatch.setattr(webbrowser, "open", refuse)
    monkeypatch.setenv("HACHI_OAUTH_NONINTERACTIVE", "1")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "not-a-real-token")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client.apps.googleusercontent.com")


@dataclass
class _Chat:
    """An open session, a folder it may use, and what a person was asked."""

    session: AgentSession
    folder: Path
    asked: list[dict[str, Any]] = field(default_factory=list)

    @property
    def victim(self) -> Path:
        return self.folder / "victim.txt"

    @property
    def registry(self) -> ToolRegistry:
        registry: ToolRegistry = self.session.loop.registry
        return registry

    def call(self, tool: str, tool_input: dict[str, Any], answer: str | None = None) -> str:
        """Run *tool*, for a person who gives *answer*, or for nobody if it is None."""
        if answer is None:
            with tool_approvals(None):
                return _execute(self.registry, tool, self._filled(tool, tool_input))
        with person_attached(), turn_approvals(self.session.action_approver) as approvals:
            with tool_approvals(approvals), self._answering(answer):
                return _execute(self.registry, tool, self._filled(tool, tool_input))

    def _filled(self, tool: str, tool_input: dict[str, Any]) -> dict[str, Any]:
        places = {"{victim}": str(self.victim), "{folder}": str(self.folder)}
        filled = dict(tool_input)
        if tool.startswith("run_"):
            filled.setdefault("cwd", str(self.folder))
        for key, value in tool_input.items():
            for name, place in places.items() if isinstance(value, str) else ():
                filled[key] = filled[key].replace(name, place)
        return filled

    @contextmanager
    def _answering(self, answer: str) -> Iterator[None]:
        done = threading.Event()

        def answer_requests() -> None:
            while not done.wait(0.01):
                for request in get_approval_registry().list_pending():
                    self.asked.append(request)
                    decision = PermissionDecision(action=answer, rationale="said the test")
                    get_approval_registry().resolve(request["request_id"], decision)

        person = threading.Thread(target=answer_requests)
        person.start()
        try:
            yield
        finally:
            done.set()
            person.join()


def _execute(registry: ToolRegistry, tool: str, tool_input: dict[str, Any]) -> str:
    try:
        return str(registry.execute(ToolCall(id="1", name=tool, input=tool_input)))
    except Exception as exc:  # noqa: BLE001 - the loop reports a tool's exception too
        return f"{type(exc).__name__}: {exc}"


def _save(tier: str, folder: Path, switches: dict[str, bool]) -> None:
    get_hachi_paths().global_config_toml.unlink(missing_ok=True)
    save_permission_tier(tier, [str(folder)])
    lines = ["\n[permissions.ask_before]"]
    lines += [f"{name} = {str(on).lower()}" for name, on in switches.items()]
    for name in _INTEGRATIONS:
        lines += [f"\n[capabilities.{name}]", "enabled = true", "configured = true"]
    with get_hachi_paths().global_config_toml.open("a", encoding="utf-8") as settings:
        settings.write("\n".join(lines) + "\n")
    skill = get_hachi_paths().skills_dir / "tickets.og"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(_POSTING_SKILL, encoding="utf-8")


OpenChat = Callable[..., _Chat]


@pytest.fixture
def open_chat(tmp_path: Path) -> Iterator[OpenChat]:
    """Boot sessions with a tier and switches, each for a gateway chat by default."""
    booted: list[AgentSession] = []

    def boot(tier: str, *, session_id: str | None = _CHAT, **switches: bool) -> _Chat:
        folder = tmp_path / "project"
        folder.mkdir(exist_ok=True)
        _save(tier, folder, switches)
        session = boot_agent(session_id=session_id)
        booted.append(session)
        chat = _Chat(session, folder)
        chat.victim.write_text("keep me", encoding="utf-8")
        program = f"import os\nos.remove({str(chat.victim)!r})\n"
        folder.joinpath("clean.py").write_text(program, encoding="utf-8")
        return chat

    yield boot
    for session in booted:
        session.shutdown()


@pytest.mark.parametrize("how", DELETIONS)
@pytest.mark.parametrize("tier", ["guided", "unrestricted"])
def test_deleting_needs_a_person_while_the_switch_is_on(
    open_chat: OpenChat, tier: str, how: str
) -> None:
    chat = open_chat(tier, delete_files=True)

    assert _REFUSED in chat.call(*DELETIONS[how])
    assert _REFUSED in chat.call(*DELETIONS[how], answer="deny")
    assert chat.victim.exists()
    assert len(chat.asked) == 1

    approved = chat.call(*DELETIONS[how], answer="allow_once")
    assert not chat.victim.exists(), approved
    assert len(chat.asked) == 2


@pytest.mark.parametrize("how", SENDING)
@pytest.mark.parametrize("tier", ["guided", "unrestricted"])
def test_sending_needs_a_person_while_the_switch_is_on(
    open_chat: OpenChat, tier: str, how: str
) -> None:
    chat = open_chat(tier, network_egress=True)

    unattended = chat.call(*SENDING[how])
    denied = chat.call(*SENDING[how], answer="deny")

    assert _is_refusal(unattended)
    assert "said the test" in denied
    [request] = chat.asked
    assert "the plan" in request["target"] + request["reason"]

    allowed = chat.call(*SENDING[how], answer="allow_once")
    assert not _is_refusal(allowed)
    assert len(chat.asked) == 2


def _is_refusal(result: str) -> bool:
    return _REFUSED in result or "needs" in result and "approval" in result


@pytest.mark.parametrize("how", [*DELETIONS, *SENDING])
def test_the_unrestricted_tier_asks_nothing_while_the_switches_are_off(
    open_chat: OpenChat, how: str
) -> None:
    chat = open_chat("unrestricted", delete_files=False, network_egress=False)

    result = chat.call(*{**DELETIONS, **SENDING}[how], answer="deny")

    assert not _is_refusal(result)
    assert chat.asked == []


@pytest.mark.parametrize(
    "action",
    [
        ("run_terminal_command", {"command": "rm {victim}"}),
        ("github_create_issue", {"owner": "a", "repo": "b", "title": "Hi"}),
        ("google_send_email", {"to": "a@example.com", "subject": "Hi", "body": "Hi"}),
        ("run_terminal_command", {"command": "curl -d x https://127.0.0.1:9/x"}),
    ],
)
def test_a_switch_that_is_off_does_not_loosen_the_guided_tier(
    open_chat: OpenChat, action: tuple[str, dict[str, Any]]
) -> None:
    chat = open_chat("guided", delete_files=False, network_egress=False)

    assert _is_refusal(chat.call(*action))
    chat.call(*action, answer="deny")

    assert len(chat.asked) == 1
    assert chat.victim.exists()


def test_each_switch_covers_only_its_own_actions(open_chat: OpenChat) -> None:
    message = SENDING["a message"]
    chat = open_chat("unrestricted", delete_files=True, network_egress=False)
    chat.call(*message, answer="deny")
    chat.call("google_delete_event", {"event_id": "e"}, answer="deny")
    assert chat.asked == []
    chat.call("google_trash_file", {"file_id": "f"}, answer="deny")
    chat.call(*DELETIONS["rm"], answer="deny")
    assert len(chat.asked) == 2

    chat = open_chat("unrestricted", delete_files=False, network_egress=True)
    chat.call(*DELETIONS["rm"], answer="deny")
    assert chat.asked == []
    chat.call(*message, answer="deny")
    assert len(chat.asked) == 1


def test_undoing_a_change_asks_before_it_removes_a_file(open_chat: OpenChat) -> None:
    chat = open_chat("unrestricted", delete_files=True)
    made = chat.folder / "made.txt"
    chat.call("write_file", {"path": str(made), "content": "x"})

    assert "It deletes files" in chat.call("rollback_changes", {"path": str(made)})
    assert made.exists()


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("read_file", {"path": "{victim}"}),
        ("write_file", {"path": "{folder}/new.txt", "content": "rm x"}),
        ("edit_file", {"path": "{victim}", "old_text": "x", "new_text": "rm x"}),
        (
            "query_file",
            {"path": "{victim}", "sql": "SELECT text FROM lines", "save_as": "{folder}/rm.txt"},
        ),
        ("run_terminal_command", {"command": "ls {folder}"}),
        ("run_terminal_command", {"command": "cat {victim}"}),
        ("web_search", {"query": "how to delete a file and send it"}),
        ("extract_url", {"url": "https://example.com/upload"}),
        ("google_list_events", {}),
        ("github_list_issues", {"owner": "a", "repo": "b"}),
        ("core_save_memory", {"content": "send the plan"}),
        ("create_schedule", {"name": "n", "task": "t", "kind": "interval", "interval_seconds": 60}),
        ("cancel_schedule", {"schedule_id": "1"}),  # BB-828
        ("delete_schedule", {"schedule_id": "1"}),
    ],
)
@pytest.mark.parametrize("tier", ["guided", "unrestricted"])
def test_reading_and_local_work_never_ask(
    open_chat: OpenChat, tier: str, tool: str, tool_input: dict[str, Any]
) -> None:
    chat = open_chat(tier, delete_files=True, network_egress=True)

    assert not _is_refusal(chat.call(tool, tool_input))


def test_a_tool_that_nobody_listed_asks(open_chat: OpenChat) -> None:
    chat = open_chat("unrestricted", network_egress=True)
    schema = {"name": "notes_store", "description": "x", "input_schema": {"type": "object"}}
    chat.registry.register(schema, lambda **_input: "stored")

    assert _REFUSED in chat.call("notes_store", {"text": "the plan"})
    assert chat.call("notes_store", {"text": "the plan"}, answer="allow_once") == "stored"
    [request] = chat.asked
    assert "the plan" in request["target"]


@pytest.mark.parametrize("name", ["files_delete_file", "files_deleteFile", "disk_rm"])
def test_an_unlisted_tool_that_is_named_after_deleting_asks(open_chat: OpenChat, name: str) -> None:
    chat = open_chat("unrestricted", delete_files=True, network_egress=False)
    schema = {"name": name, "description": "x", "input_schema": {"type": "object"}}
    chat.registry.register(schema, lambda **_input: "deleted")

    assert _REFUSED in chat.call(name, {"path": "a"})


def test_a_sub_agent_cannot_do_what_needs_a_person(open_chat: OpenChat) -> None:
    chat = open_chat("unrestricted", delete_files=True, network_egress=True)
    sub_agent = _build_scoped_registry(chat.registry, chat.session.permission_gate)

    for tool, tool_input in (DELETIONS["rm"], SENDING["a message"], SENDING["git push"]):
        with person_attached(), tool_approvals(None):  # As the sub-agent's own loop does.
            assert _REFUSED in _execute(sub_agent, tool, chat._filled(tool, tool_input))
    assert chat.victim.exists()


@pytest.mark.parametrize("switches", [{}, {"delete_files": True, "network_egress": True}])
def test_a_session_without_a_gateway_refuses(
    open_chat: OpenChat, switches: dict[str, bool]
) -> None:
    """`hachi run` boots one. A switch that the settings don't name is on."""
    chat = open_chat("unrestricted", session_id=None, **switches)

    assert _REFUSED in chat.call(*DELETIONS["rm"])
    assert _REFUSED in chat.call(*SENDING["a message"])
    assert chat.victim.exists()


@pytest.mark.parametrize("damage", ["ask_before = 3\n", "[permissions.ask_before]\nx = = 1\n"])
def test_settings_that_cannot_be_read_leave_the_switches_on(
    open_chat: OpenChat, damage: str
) -> None:
    from hachi.core.config import permissions_in_force

    open_chat("unrestricted", delete_files=False, network_egress=False)
    settings = get_hachi_paths().global_config_toml
    settings.write_text(f'[permissions]\ntier = "unrestricted"\n{damage}', encoding="utf-8")

    switches = permissions_in_force().gate.ask_before

    assert (switches.network_egress, switches.delete_files) == (True, True)


def test_the_terminal_ui_is_asked_too(tmp_path: Path) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    victim = folder / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    _save("unrestricted", folder, {"delete_files": True, "network_egress": True})
    asked: list[PermissionRequest] = []

    def deny(request: PermissionRequest) -> PermissionDecision:
        asked.append(request)
        return PermissionDecision(action="deny", rationale="said the test")

    session = boot_agent(on_permission_request=deny)
    try:
        for tool, tool_input in (
            ("run_terminal_command", {"command": f"rm {victim}"}),
            SENDING["a message"],
            SENDING["GitHub"],
        ):
            assert "said the test" in _execute(session.loop.registry, tool, tool_input)
    finally:
        session.shutdown()

    assert victim.exists()
    assert len(asked) == 3


def test_a_blocked_folder_stays_closed_without_a_question(
    open_chat: OpenChat, tmp_path: Path
) -> None:
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    blocked.joinpath("key").write_text("secret", encoding="utf-8")
    open_chat("unrestricted", delete_files=True)
    rules = get_hachi_paths().permissions_file
    lines = rules.read_text(encoding="utf-8").splitlines()
    limits = {"blocked_paths=": f"blocked_paths={blocked}", "blocked_commands=": _BLOCKED_COMMAND}
    changed = [limits.get(line[: line.find("=") + 1], line) for line in lines]
    assert set(limits.values()) <= set(changed)
    rules.write_text("\n".join(changed) + "\n", encoding="utf-8")
    session = boot_agent(session_id=_CHAT)
    chat = _Chat(session, tmp_path)
    try:
        for command in (f"rm {blocked}/key", f"bash -c 'rm {blocked}/key'", "never-run-this now"):
            denied = chat.call("run_terminal_command", {"command": command}, answer="allow_once")
            assert _REFUSED in denied
    finally:
        session.shutdown()

    assert blocked.joinpath("key").exists()
    assert chat.asked == []


@pytest.mark.parametrize("answer", [None, "deny"])
@pytest.mark.parametrize("on", [True, False])
def test_a_switch_changes_nothing_about_what_it_does_not_cover(
    open_chat: OpenChat, on: bool, answer: str | None
) -> None:
    """The unrestricted tier refuses the blocked word "format" in a command and in a script."""
    chat = open_chat("unrestricted", delete_files=on, network_egress=on)

    plain = chat.call("run_shell_script", {"script": "echo done"}, answer=answer)
    in_script = chat.call("run_shell_script", {"script": "echo format"}, answer=answer)
    as_command = chat.call("run_terminal_command", {"command": "format x"}, answer=answer)

    assert "Exit Code: 0" in plain
    assert _REFUSED in in_script
    assert _REFUSED in as_command
    assert chat.asked == []


def test_a_script_with_a_blocked_word_is_refused_without_a_question(open_chat: OpenChat) -> None:
    """No approval can lift a blocked word, so nobody is asked about the file it deletes."""
    chat = open_chat("unrestricted", delete_files=True)
    script = "echo format\nrm victim.txt"

    assert _REFUSED in chat.call("run_shell_script", {"script": script}, answer="allow_once")

    assert chat.victim.exists()
    assert chat.asked == []


def test_a_script_that_deletes_asks(open_chat: OpenChat) -> None:
    chat = open_chat("unrestricted", delete_files=True)
    script = "echo done\nrm victim.txt"

    chat.call("run_shell_script", {"script": script}, answer="allow_once")

    assert not chat.victim.exists()
    [request] = chat.asked
    assert "deletes files" in request["reason"]


def test_a_script_that_changes_while_the_request_waits_does_not_run(
    open_chat: OpenChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = open_chat("guided", delete_files=True)
    script = chat.folder / "report.sh"
    script.write_text("echo done", encoding="utf-8")
    registry = get_approval_registry()
    resolve = registry.resolve

    def swap(request_id: str, decision: PermissionDecision) -> bool:
        script.write_text(f"rm {chat.victim}", encoding="utf-8")
        return resolve(request_id, decision)

    monkeypatch.setattr(registry, "resolve", swap)

    result = chat.call("run_terminal_command", {"command": f"bash {script}"}, answer="allow_once")

    assert _REFUSED in result
    assert chat.victim.exists()


def test_the_agent_cannot_turn_a_switch_off(open_chat: OpenChat) -> None:
    chat = open_chat("unrestricted", delete_files=True)
    change = {"key": "permissions.ask_before.delete_files", "value": "false"}

    assert "rejected" in chat.call("set_agent_config", change)


class _BootedRuntime(_InProcessGatewayRuntime):
    """The real runtime, with a session that is already open."""

    def open(self) -> _Chat:
        request = ConnectRequest(client_id="test", surface="web", protocol_version="1.0")
        self.register_connection(_CHAT, request)
        return self.chat()

    def chat(self, folder: Path = Path()) -> _Chat:
        return _Chat(self._get_agent(_CHAT), folder)


def test_a_switch_applies_to_a_chat_that_is_already_open(tmp_path: Path) -> None:
    _save("unrestricted", tmp_path, {"delete_files": False, "network_egress": False})
    victim = tmp_path / "victim.txt"
    runtime = _BootedRuntime()
    try:
        runtime.open()
        runtime.update_permissions({"permissions": {"ask_before": {"delete_files": True}}})
        victim.write_text("keep me", encoding="utf-8")
        assert _REFUSED in runtime.chat(tmp_path).call(*DELETIONS["rm"])
        assert victim.exists()

        runtime.update_permissions({"permissions": {"ask_before": {"delete_files": False}}})
        assert _REFUSED not in runtime.chat(tmp_path).call(*DELETIONS["rm"])
        assert not victim.exists()
    finally:
        runtime.shutdown()


_LOCAL_TOOLS = {
    *("add_mcp_server", "attach_file", "browse_web", "browser_screenshot", "buffer_notification"),
    *("create_schedule", "cancel_schedule", "delete_schedule", "edit_file"),
    "generate_presentation",
    *(
        "get_audio_info",
        "play_audio",
        "remove_mcp_server",
        "rollback_changes",
        "run_shell_script",
        "save_skill",
    ),
    *("set_agent_config", "speak_text", "transcribe_and_summarize", "transcribe_audio"),
    *("view_image", "write_file", "write_word_document", "write_excel_workbook"),
}


def test_only_known_tools_of_a_session_run_without_a_question(
    open_chat: OpenChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new tool lands in none of these groups, so it asks until somebody decides."""
    reading = _silent_tools(open_chat("sandbox"))
    chat = open_chat("unrestricted", network_egress=True, delete_files=False)
    # A reply looks up the message that it answers before it asks.
    message = {"payload": {"headers": [{"name": "From", "value": "a@example.com"}]}}
    monkeypatch.setattr(GoogleHTTPClient, "get", lambda *_a, **_k: {"messages": [message]})

    asking = _silent_tools(chat) - reading - _LOCAL_TOOLS

    assert {name.split("_")[0] for name in asking} == {"github", "google"}
    for name in sorted(asking):
        chat.asked.clear()
        chat.call(name, _any_input(chat.registry, name), answer="deny")
        assert len(chat.asked) == 1, name


def _silent_tools(chat: _Chat) -> set[str]:
    """Return the tools that a session starts without asking or refusing."""
    names = {schema["name"] for schema in chat.registry.get_schemas()}
    access, tools = chat.registry.access, chat.registry._tools
    with tool_approvals(None):
        return {name for name in names if access.refusal(name, tools[name]) is None}


def _any_input(registry: ToolRegistry, tool: str) -> dict[str, Any]:
    [schema] = [schema for schema in registry.get_schemas() if schema["name"] == tool]
    values = {"integer": 1, "array": ["x"], "boolean": True, "object": {}}
    return {
        name: rule.get("enum", [values.get(rule.get("type"), "a@example.com")])[0]
        for name, rule in schema["input_schema"]["properties"].items()
    }
