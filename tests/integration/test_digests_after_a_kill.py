"""A conversation that Hachi had no time to end gets its digest at the next start (BB-646)."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable

import pytest

from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.shared_services import ProcessSharedServices
from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import ModelServer, configure

_OPEN_A_CHAT = """
import sys
from hachi.core.sessions import SessionStore
store = SessionStore()
store.links.hold(sys.argv[1], 1)
print("open", flush=True)
sys.stdin.read()
"""


@pytest.mark.usefixtures("decoy")
def test_the_next_start_keeps_a_digest_of_a_conversation_that_never_ended(
    chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    configure(chosen)
    killed = boot()
    killed.chat("Please call the gardener on Friday about the apple trees.")

    found = _search(_start_again(boot), "gardener")

    assert [episode["id"] for episode in found] == [_digest_of(killed)]
    assert "apple trees" in found[0]["content"]


@pytest.mark.usefixtures("decoy")
def test_a_conversation_that_another_hachi_has_open_gets_no_digest(
    chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    """A one-off command wrote it, and the open chat then found itself as a past session."""
    configure(chosen)
    still_open = boot()
    still_open.chat("Please call the gardener on Friday about the apple trees.")
    command = [sys.executable, "-c", _OPEN_A_CHAT, str(still_open._session_id)]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as other:
        assert other.stdout is not None
        assert other.stdout.readline() == "open\n"

        found = _search(_start_again(boot), "gardener")
        other.kill()

    assert found == []


@pytest.mark.usefixtures("decoy")
def test_a_conversation_without_messages_gets_no_digest(
    chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    configure(chosen)
    unused = boot()

    later = _start_again(boot)

    assert later.memory_provider is not None
    assert unused._session_id is not None
    assert not later.memory_provider.has_episode(unused._session_id)


def _start_again(boot: Callable[[], AgentSession]) -> AgentSession:
    """Boot as a new process does, while the first session has never ended."""
    ProcessSharedServices.clear()
    return boot()


def _search(session: AgentSession, query: str) -> list[dict[str, str]]:
    assert session.memory_provider is not None
    return session.memory_provider.search_episodes(query)


def _digest_of(session: AgentSession) -> str:
    return f"journal/{session._session_id}:episode-{session._session_id}"


@pytest.mark.usefixtures("decoy")
def test_a_chat_that_goes_on_after_a_restart_does_not_recall_itself(chosen: ModelServer) -> None:
    """Its digest repeated the messages that the model already had."""
    configure(chosen)
    with run_gateway() as gateway:
        chat = gateway.open_session()
        gateway.say(chat, "Please call the gardener on Friday about the apple trees.")

    with run_gateway() as gateway:
        gateway.say(chat, "When do I call the gardener?")
        gateway.say(gateway.open_session(), "What about the gardener?")

    assert "Past session" not in chosen.wait_for("When do I call the gardener?")["body"]
    assert "Past session" in chosen.wait_for("What about the gardener?")["body"]


@pytest.mark.usefixtures("decoy")
def test_a_chat_that_goes_on_does_not_find_its_digest_as_related_memory(
    chosen: ModelServer,
) -> None:
    """The part of the recall that follows the links between memories found it (BB-713)."""
    configure(chosen)
    with run_gateway() as gateway:
        chat = gateway.open_session()
        gateway.say(chat, "Please call the gardener on Friday about the apple trees.")

    with run_gateway() as gateway:
        gateway.say(chat, "When do I call the gardener?")
        gateway.say(gateway.open_session(), "What about the gardener?")

    header = "[Related memory (graph)]"
    assert header not in chosen.wait_for("When do I call the gardener?")["body"]
    assert header in chosen.wait_for("What about the gardener?")["body"]
