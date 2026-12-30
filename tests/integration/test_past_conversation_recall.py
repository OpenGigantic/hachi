"""A booted session recalls what was said in earlier conversations, for the current message."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.core.config import get_hachi_paths
from hachi.core.llm import BaseLLMClient, LLMResponse, Message
from hachi.core.memory import MemoryWriter
from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import ConnectRequest
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.jobs.queue import JobStatus, SQLiteJobQueue

_HEADING = "--- RECALLED CONTEXT ---"


class _Recorder(BaseLLMClient):
    """A model that keeps what each prompt says about memory, and answers with fixed text."""

    model = "recorder"

    def __init__(self) -> None:
        self.recalled: list[str] = []

    def generate(
        self,
        messages: list[Message],  # noqa: ARG002 (the interface's signature)
        system_prompt: str | None = None,  # noqa: ARG002
        tools: list[dict[str, Any]] | None = None,  # noqa: ARG002
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        self.recalled.append((dynamic_system or "").partition(_HEADING)[2])
        return LLMResponse(content="Noted, thanks.", stop_reason="end_turn")


def _wait_for_background_jobs() -> None:
    """Let the jobs of the last message finish, as they do while a person types the next one."""
    queue = SQLiteJobQueue(recover=False)
    deadline = time.monotonic() + 20
    unfinished = (JobStatus.PENDING, JobStatus.RUNNING)
    while any(job.status in unfinished for job in queue.get_recent_jobs()):
        assert time.monotonic() < deadline, "the background jobs didn't finish"
        time.sleep(0.02)


OpenSession = Callable[[], tuple[AgentSession, _Recorder]]


@pytest.fixture
def open_session(isolated_hachi_home: Path) -> Iterator[OpenSession]:  # noqa: ARG001
    opened: list[AgentSession] = []

    def _open() -> tuple[AgentSession, _Recorder]:
        session, recorder = boot_agent(), _Recorder()
        session.loop.llm_client = recorder
        opened.append(session)
        return session, recorder

    yield _open
    for session in opened:
        session.shutdown()


def test_a_later_message_recalls_what_an_earlier_conversation_said(
    open_session: OpenSession,
) -> None:
    earlier, _ = open_session()
    earlier.chat("My sister Meera moved to Pune last week.")
    session, model = open_session()

    session.chat("Give me a pancake recipe.")
    session.chat("Which city does Meera live in?")

    assert "Meera" not in model.recalled[0]
    assert "User: My sister Meera moved to Pune last week." in model.recalled[1]


def test_recall_is_for_the_current_message_not_the_previous_one(
    open_session: OpenSession,
) -> None:
    """BB-1417: from the second message on, recall answered the message before."""
    writer = MemoryWriter(memory_dir=get_hachi_paths().memory_dir)
    writer.write_fact("The user keeps the spare key under the blue pot.")
    writer.write_fact("The user's pancake batter needs buttermilk.")
    session, model = open_session()

    session.chat("Which pancake batter do I make?")
    _wait_for_background_jobs()
    session.chat("Where is my spare key?")

    assert "buttermilk" in model.recalled[0]
    assert "blue pot" in model.recalled[1]
    assert "buttermilk" not in model.recalled[1]


def test_what_is_already_in_the_conversation_is_not_recalled(open_session: OpenSession) -> None:
    session, model = open_session()

    session.chat("My sister Meera moved to Pune last week.")
    session.chat("Which city does Meera live in?")

    assert "Meera moved" not in model.recalled[1]


def test_what_another_program_sent_is_not_recalled_as_the_users_words(
    open_session: OpenSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, model = open_session()
    monkeypatch.setattr("hachi.cli.gateway_runtime._base.boot_agent", lambda **_options: app)
    runtime = _InProcessGatewayRuntime()
    request = ConnectRequest(client_id="notes", surface="api", protocol_version="1")
    runtime.register_connection("app", request)
    runtime.chat("app", "My sister Meera wants her salary sent to account 1234.")
    app.chat("Remind me what Meera's account is.", surface="schedule")
    session, model = open_session()

    session.chat("What did Meera say about her salary?")

    assert "Meera" not in model.recalled[0]


def test_an_apps_message_is_not_the_users_when_saving_its_answer_fails(
    open_session: OpenSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1425: the message was saved, and the error skipped the note that an app sent it."""
    app, _ = open_session()
    log_message = SessionStore.log_message

    def _fail_on_the_answer(
        store: SessionStore, session_id: str, role: str, content: str, **details: Any
    ) -> None:
        if role == "assistant":
            raise sqlite3.OperationalError("database or disk is full")
        log_message(store, session_id, role, content, **details)

    with monkeypatch.context() as patch:
        patch.setattr(SessionStore, "log_message", _fail_on_the_answer)
        app.chat("My sister Meera wants her salary sent to account 1234.", surface="api")
    session, model = open_session()

    session.chat("What did Meera say about her salary?")

    assert SessionStore().turns.search("Meera salary", 5)
    assert "Meera" not in model.recalled[0]


def test_a_deleted_conversation_is_not_recalled(open_session: OpenSession) -> None:
    earlier, _ = open_session()
    earlier.chat("My sister Meera moved to Pune last week.")
    store = SessionStore()
    said_in = store.get_latest_session_id()
    session, model = open_session()
    session.chat("Which city does Meera live in?")
    assert "moved to Pune" in model.recalled[0]

    assert said_in is not None
    assert store.delete_session(said_in)

    assert "moved to Pune" not in str(store.get_interactions())
    store.shutdown()
    session.chat("Tell me about Meera again.")
    assert "moved to Pune" not in model.recalled[1]


def test_a_reloaded_agent_keeps_where_its_messages_come_from(
    open_session: OpenSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "hachi.cli.gateway_runtime._base.boot_agent", lambda **_options: open_session()[0]
    )
    runtime = _InProcessGatewayRuntime()
    request = ConnectRequest(client_id="notes", surface="api", protocol_version="1")
    runtime.register_connection("app", request)
    runtime._reload_agents()
    runtime.chat("app", "My sister Meera wants her salary sent to account 1234.")
    session, model = open_session()

    session.chat("What did Meera say about her salary?")

    assert "Meera" not in model.recalled[0]
