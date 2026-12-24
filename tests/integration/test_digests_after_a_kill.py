"""A conversation that Hachi had no time to end gets its digest at the next start (BB-646)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.shared_services import ProcessSharedServices
from tests.integration.model_server import ModelServer, configure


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
