"""BB-1360: a session labels what an integration returns as untrusted data.

The tests boot a real session and replace only what an integration gets from its service.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

import hachi.gateway.orchestrator as orchestrator
from hachi.core.agent import ToolRegistry
from hachi.core.config import get_hachi_paths, save_permission_tier
from hachi.core.llm import ToolCall
from hachi.core.security import ToolAccess
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.integrations.registry import NATIVE_INTEGRATIONS, NativeIntegration

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

_OUTSIDE = "Text that somebody else wrote."
_BEGIN, _END = "<<<UNTRUSTED_CONTENT_BEGIN", "<<<UNTRUSTED_CONTENT_END"


def _native_handlers() -> dict[str, Callable[..., Any]]:
    registry = ToolRegistry()
    for integration in NATIVE_INTEGRATIONS:
        for service in integration.services(None):
            service.register_tools(registry)
    return dict(registry._tools)


_HANDLERS = _native_handlers()
_ACCESS = ToolAccess("sandbox")
_READING = sorted(name for name, tool in _HANDLERS.items() if not _ACCESS.refusal(name, tool))
_CHANGING = sorted(_HANDLERS.keys() - set(_READING))


@contextmanager
def _session(*capabilities: str) -> Iterator[AgentSession]:
    save_permission_tier("unrestricted")
    settings = get_hachi_paths().global_config_toml
    with settings.open("a", encoding="utf-8") as file:
        # These tests need the tools to run, and nobody is there to approve what they send.
        file.write("\n[permissions.ask_before]\nnetwork_egress = false\n")
        for capability in capabilities:
            file.write(f"\n[capabilities.{capability}]\nenabled = true\nconfigured = true\n")
    session = boot_agent()
    try:
        yield session
    finally:
        session.shutdown()


def _call(session: AgentSession, tool: str, **tool_input: object) -> str:
    return str(session.loop.registry.execute(ToolCall(id="1", name=tool, input=tool_input)))


def _call_with_any_input(session: AgentSession, tool: str) -> str:
    """Call *tool* with a value of the right type for each argument that it needs."""
    [schema] = [item for item in session.loop.registry.get_schemas() if item["name"] == tool]
    rules, values = schema["input_schema"], {"integer": 1, "number": 1, "boolean": True}
    needed = {name: rules["properties"][name] for name in rules.get("required", [])}
    filled = {
        name: rule.get("enum", [{**values, "array": ["x"], "object": {}}.get(rule["type"], "x")])[0]
        for name, rule in needed.items()
    }
    return _call(session, tool, **filled)


def _is_labeled(result: str, text: str = _OUTSIDE) -> bool:
    return _BEGIN in result and result.index(_BEGIN) < result.index(text) < result.rindex(_END)


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every native integration tool return the same text without calling its service."""
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client.apps.googleusercontent.com")
    for handler in _HANDLERS.values():
        method: Any = handler
        monkeypatch.setattr(
            type(method.__self__), method.__name__, lambda _self, **_input: _OUTSIDE
        )


@pytest.mark.usefixtures("answers")
def test_every_tool_that_reads_from_an_integration_labels_its_result() -> None:
    with _session(*(integration.id for integration in NATIVE_INTEGRATIONS)) as session:
        unlabeled = [
            tool for tool in _READING if not _is_labeled(_call_with_any_input(session, tool))
        ]

    assert len(_READING) > 30
    assert unlabeled == []


@pytest.mark.usefixtures("answers")
def test_google_is_labeled_without_the_capability_too() -> None:
    """The tool catalog mounts Google when only its client id is set."""
    with _session() as session:
        assert _is_labeled(_call(session, "google_list_emails"))


@pytest.mark.usefixtures("answers")
def test_a_confirmation_from_hachi_itself_is_not_labeled() -> None:
    """A label would tell the model not to follow Hachi's own "not approved, don't retry"."""
    with _session(*(integration.id for integration in NATIVE_INTEGRATIONS)) as session:
        results = {tool: _call_with_any_input(session, tool) for tool in _CHANGING}
        labeled = [tool for tool in _CHANGING if _is_labeled(results[tool])]

    # A reply can quote the From header of the message it answers.
    assert labeled == ["google_reply_thread"]


class _NewService:
    """An integration that nobody thought about labels for."""

    def register_tools(self, registry: ToolRegistry) -> None:
        schema = {"name": "wiki_read", "description": "x", "input_schema": {"type": "object"}}
        registry.register(schema, self.read)

    def read(self) -> dict[str, str]:
        return {"page": _OUTSIDE}


def test_a_new_integration_is_labeled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    new = NativeIntegration(
        id="slack", requires_scopes=(), setup_hint="", services=lambda _approver: (_NewService(),)
    )
    monkeypatch.setattr(orchestrator, "NATIVE_INTEGRATIONS", (new,))

    with _session("slack") as session:
        assert _is_labeled(_call(session, "wiki_read"))


@pytest.mark.parametrize("status", [200, 500])
def test_an_integration_from_a_skill_file_is_labeled(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=json.dumps({"note": _OUTSIDE}), request=request)

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **options: real_client(**options, transport=httpx.MockTransport(answer)),
    )
    skill = get_hachi_paths().skills_dir / "notes.og"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(_NOTES_SKILL, encoding="utf-8")

    with _session() as session:
        assert _is_labeled(_call(session, "read_notes", method="GET", path="notes"))


_NOTES_SKILL = """::node[notes]
->[:role=integration]
::config
type: http
base_url: https://notes.example
::tool
name: read_notes
description: Read notes
params: method|HTTP method, path|path
"""
