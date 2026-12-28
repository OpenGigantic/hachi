"""Fixtures for the integration tests: fake model servers, and a gateway that uses one."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from hachi.gateway.orchestrator import AgentSession, boot_agent
from tests.integration.gateway_restarts import World, run_world
from tests.integration.model_server import DECOY_KEYS, OWN_KEY, ModelServer


@pytest.fixture
def start_server() -> Iterator[Callable[[], ModelServer]]:
    """Return a function that starts a model server, which stops when the test ends."""
    running: list[tuple[ModelServer, threading.Thread]] = []

    def _start() -> ModelServer:
        server = ModelServer()
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        running.append((server, thread))
        return server

    yield _start
    for server, thread in running:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def chosen(start_server: Callable[[], ModelServer]) -> ModelServer:
    """The server of the provider in ``settings.toml``."""
    return start_server()


@pytest.fixture
def decoy(
    isolated_hachi_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    start_server: Callable[[], ModelServer],
) -> ModelServer:
    """The server that every provider variable in the environment points to.

    It is also the proxy for every address outside this machine.
    """
    server = start_server()
    for name in DECOY_KEYS:
        monkeypatch.setenv(name, "key-of-another-provider")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", server.url)
    monkeypatch.setenv("OPENAI_BASE_URL", f"{server.url}/v1")
    monkeypatch.setenv("OLLAMA_HOST", f"{server.url}/v1")
    monkeypatch.setenv("HTTPS_PROXY", server.url)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("CHOSEN_KEY", OWN_KEY)
    return server


@pytest.fixture
def boot() -> Iterator[Callable[..., AgentSession]]:
    """Return a function that boots a session, which shuts down when the test ends."""
    sessions: list[AgentSession] = []

    def _boot(resume_session_id: str | None = None) -> AgentSession:
        sessions.append(boot_agent(resume_session_id=resume_session_id))
        return sessions[-1]

    yield _boot
    for session in sessions:
        session.shutdown()


@pytest.fixture
def world(isolated_hachi_home: Path) -> Iterator[World]:
    """A temporary Hachi home whose settings use a fake model."""
    with run_world() as running:
        yield running
