"""BB-778: a turn outlasts a provider's limit on the requests per minute."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.events import LLM_RETRY
from hachi.core.llm import AnthropicClient, BaseLLMClient, OpenAICompatibleClient
from tests.integration.model_server import ModelServer

_REFUSAL = '{"error": {"message": "Rate limit exceeded", "code": "rate_limit_exceeded_error"}}'
_NO_CREDIT = '{"error": {"message": "You have no credit left.", "code": "insufficient_quota"}}'

_Refuse = Callable[..., None]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModelServer]:
    # A hundredth of the usual waits, so that a "minute" lasts 0.6 seconds.
    monkeypatch.setattr("hachi.core.agent._loop._LLM_RETRY_BASE_DELAY", 0.01)
    server = ModelServer()
    thread = threading.Thread(target=server.serve_forever, args=(0.02,))
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def refuse(server: ModelServer) -> Iterator[_Refuse]:
    """Return a function that makes the server refuse calls, for some seconds or for good."""
    timers: list[threading.Timer] = []

    def _refuse(seconds: float | None = None, body: str = _REFUSAL, **headers: str) -> None:
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        server.raw = (429, {"Content-Length": str(len(body)), **named}, body)
        if seconds is not None:
            timers.append(threading.Timer(seconds, setattr, (server, "raw", None)))
            timers[-1].start()

    yield _refuse
    for timer in timers:
        timer.cancel()


def _ask(server: ModelServer, events: list[dict[str, Any]] | None = None) -> str:
    def note(event: str, data: dict[str, Any]) -> None:
        if event == LLM_RETRY and events is not None:
            events.append(data)

    client = OpenAICompatibleClient(f"{server.url}/v1", "m", api_key="k")
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory(), on_event=note)
    loop.add_user_message("Hello")
    return str(loop.run())


def test_a_turn_goes_on_when_the_limit_ends(server: ModelServer, refuse: _Refuse) -> None:
    """It gave up after the third try, 3 seconds later, and the whole answer was lost."""
    refuse(seconds=0.4)
    events: list[dict[str, Any]] = []

    assert _ask(server, events) == "Noted."
    assert [event["rate_limited"] for event in events] == [True] * len(events)
    assert events[0]["wait_seconds"] == pytest.approx(0.05)


@pytest.mark.parametrize("as_date", [False, True])
def test_a_turn_waits_as_long_as_the_provider_asks(
    server: ModelServer, refuse: _Refuse, as_date: bool
) -> None:
    until = format_datetime(datetime.now(UTC) + timedelta(seconds=2), usegmt=True)
    refuse(seconds=0.4, Retry_After=until if as_date else "0.6")

    assert _ask(server) == "Noted."
    assert len(server.requests) == 2


@pytest.mark.parametrize(
    ("body", "headers", "tries"),
    [
        (_REFUSAL, {"Retry_After": "3600"}, 1),
        (_NO_CREDIT, {}, 3),
        (_REFUSAL, {}, 4),
        (_REFUSAL, {"Retry_After": "Fri, 31 Dec 9999 23:59:59 -1200"}, 4),  # BB-812
    ],
    ids=["a limit per day", "no credit", "a limit that stays", "a date that no clock reaches"],
)
def test_a_turn_gives_up_when_waiting_does_not_help(
    server: ModelServer, refuse: _Refuse, body: str, headers: dict[str, str], tries: int
) -> None:
    refuse(body=body, **headers)
    started = time.monotonic()

    with pytest.raises(httpx.HTTPStatusError):
        _ask(server)
    assert len(server.requests) == tries
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("kind", ["openai-compatible", "anthropic"])
def test_a_stop_ends_the_wait(server: ModelServer, refuse: _Refuse, kind: str) -> None:
    refuse(Retry_After="30")
    client: BaseLLMClient = OpenAICompatibleClient(f"{server.url}/v1", "m", api_key="k")
    if kind == "anthropic":
        client = AnthropicClient("k", "claude-haiku-5-5", base_url=server.url)
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory())
    loop.add_user_message("Hello")
    stop = threading.Timer(0.5, loop.cancel)
    stop.start()
    started = time.monotonic()

    assert loop.run() == "[CANCELLED]"
    assert time.monotonic() - started < 5
