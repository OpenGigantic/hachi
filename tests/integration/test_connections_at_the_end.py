"""A session that ends closes its connections to the model, but none that is in use.

The model server on this machine keeps a connection open after an answer, as real ones do.
"""

from __future__ import annotations

import gc
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest

from hachi.core.llm import AnthropicClient, Message, OpenAICompatibleClient
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelHandler, ModelServer, configure

PATIENCE = 15.0


class _Connections:
    """Counts the connections that a server has open."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self.open = 0
        self.opened = 0

    def add(self, number: int) -> None:
        with self._changed:
            self.open += number
            self.opened += max(number, 0)
            self._changed.notify_all()

    def wait_until_closed(self) -> int:
        """Return how many are still open once all are closed, or after a while."""
        with self._changed:
            self._changed.wait_for(lambda: self.open == 0, timeout=PATIENCE)
            return self.open


@pytest.fixture
def connections(chosen: ModelServer) -> _Connections:
    """The connections of the chosen server, which keeps them open between requests."""
    counted = _Connections()

    class _KeepAliveHandler(ModelHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            counted.add(1)

        def finish(self) -> None:
            super().finish()
            counted.add(-1)

        def _send(self, status: int, text: str) -> None:
            stream = text.startswith(("event:", "data:"))
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            self.send_header("Content-Length", str(len(text.encode())))
            self.end_headers()
            middle = text.index("\n\n") + 2 if stream else len(text) // 2
            self.wfile.write(text[:middle].encode())
            self.wfile.flush()
            self.server.during_answer()
            self.wfile.write(text[middle:].encode())

    chosen.RequestHandlerClass = _KeepAliveHandler
    return counted


@pytest.fixture
def _no_garbage_collection() -> Iterator[None]:
    """Keep the garbage collector from closing connections that Hachi forgot."""
    gc.collect()
    gc.disable()
    yield
    gc.enable()


every_provider = pytest.mark.parametrize("kind", ["anthropic", "openai-compatible"])


@every_provider
@pytest.mark.usefixtures("_no_garbage_collection")
def test_an_ended_session_leaves_no_connection_open(
    kind: str,
    decoy: ModelServer,
    chosen: ModelServer,
    connections: _Connections,
    boot: Callable[..., AgentSession],
) -> None:
    """BB-1461: on Anthropic, each turn left a connection open."""
    configure(chosen, kind, "a-model")
    session = boot()
    for number in range(3):
        session.chat(f"This is message {number}.")

    session.shutdown()

    assert connections.opened > 0
    assert connections.wait_until_closed() == 0


def _anthropic(server: ModelServer) -> AnthropicClient:
    return AnthropicClient("k", "a-model", base_url=server.url)


def _openai(server: ModelServer) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(f"{server.url}/v1", "a-model", api_key="k")


every_client = pytest.mark.parametrize(
    "build", [_anthropic, _openai], ids=["anthropic", "openai-compatible"]
)
Build = Callable[[ModelServer], AnthropicClient | OpenAICompatibleClient]


@every_client
@pytest.mark.usefixtures("_no_garbage_collection")
def test_a_closed_client_leaves_no_connection_open(
    build: Build, chosen: ModelServer, connections: _Connections
) -> None:
    client = build(chosen)
    client.generate([Message(role="user", content="hello")])
    assert connections.open == 1

    client.close()

    assert connections.wait_until_closed() == 0


@every_client
@pytest.mark.usefixtures("_no_garbage_collection")
def test_a_forgotten_client_leaves_no_connection_open(
    build: Build, chosen: ModelServer, connections: _Connections
) -> None:
    build(chosen).generate([Message(role="user", content="hello")])

    assert connections.opened == 1
    assert connections.wait_until_closed() == 0


@every_client
@pytest.mark.parametrize("streams", [False, True], ids=["whole", "streamed"])
@pytest.mark.usefixtures("_no_garbage_collection")
def test_an_answer_that_still_arrives_is_read_to_its_end(
    build: Build, streams: bool, chosen: ModelServer, connections: _Connections
) -> None:
    """BB-1462: a worker of another session can still be reading the answer for a title."""
    has_begun, may_go_on = threading.Event(), threading.Event()

    def _wait() -> None:
        has_begun.set()
        may_go_on.wait(PATIENCE)

    chosen.during_answer = _wait  # type: ignore[assignment]
    client = build(chosen)

    def _ask() -> str:
        messages = [Message(role="user", content="hello")]
        if streams:
            return "".join(client.generate_stream(messages))
        return client.generate(messages).content

    with ThreadPoolExecutor() as threads:
        answer = threads.submit(_ask)
        assert has_begun.wait(PATIENCE)
        client.close()
        may_go_on.set()

        assert answer.result(PATIENCE) in {chosen.answer, chosen.title}
    assert connections.wait_until_closed() == 0
