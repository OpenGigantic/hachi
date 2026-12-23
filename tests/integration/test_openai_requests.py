"""Each request of the OpenAI-compatible API stands alone (BB-412, BB-413, BB-416).

An OpenAI client sends its whole conversation every time, and expects the server to keep
nothing. The gateway, the runtime, and the agents are real; only the model is fake.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest

from hachi.cli.gateway_server import _gateway_readiness_probe
from tests.integration.gateway_restarts import (
    COST_OF_A_TURN,
    Gateway,
    World,
    first_run,
    run_gateway,
    sql,
)

_BOTH_MODES = pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with run_gateway() as running:
        yield running


def _user(text: str) -> dict[str, str]:
    return {"role": "user", "content": text}


def _post(
    gateway: Gateway, *messages: dict[str, Any], stream: bool = False, **more: Any
) -> httpx.Response:
    body = {"messages": list(messages), "stream": stream, **more}
    return gateway.http.post("/v1/chat/completions", json=body)


def _chunks(response: httpx.Response) -> list[dict[str, Any]]:
    """Return the events of a stream, which has to end as OpenAI's do."""
    events = response.text.removesuffix("\n\n").split("\n\n")
    assert events.pop() == "data: [DONE]", response.text
    return [json.loads(event.removeprefix("data: ")) for event in events]


def _answer(response: httpx.Response, stream: bool) -> str:
    assert response.status_code == 200, response.text
    if not stream:
        return str(response.json()["choices"][0]["message"]["content"])
    return "".join(c["choices"][0]["delta"].get("content", "") for c in _chunks(response))


@_BOTH_MODES
def test_more_requests_than_the_gateway_has_sessions_are_all_answered(
    world: World, monkeypatch: pytest.MonkeyPatch, stream: bool
) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "2")
    with run_gateway() as gateway:
        gateway.open_session()
        for i in range(4):
            assert _answer(_post(gateway, _user(f"q{i}"), stream=stream), stream) == f"RESULT q{i}"
        assert len(gateway.plane._connections) == 1  # The one that this test opened.


@_BOTH_MODES
def test_the_model_gets_the_conversation_that_the_client_sent(
    world: World, gateway: Gateway, stream: bool
) -> None:
    said = [_user("my word is PINEAPPLE"), {"role": "assistant", "content": "Noted."}]

    answer = _answer(_post(gateway, *said, _user("what is it?"), stream=stream), stream)

    assert answer == "RESULT what is it?"
    assert world.model.user_texts() == ["my word is PINEAPPLE", "what is it?"]
    assert world.model.reply_texts() == ["Noted."]


@_BOTH_MODES
def test_a_client_never_gets_the_conversation_of_another(
    world: World, gateway: Gateway, stream: bool
) -> None:
    _answer(_post(gateway, _user("I am the first client"), stream=stream), stream)
    _answer(_post(gateway, _user("I am the second"), stream=stream), stream)

    assert world.model.user_texts() == ["I am the second"]
    assert "first client" not in json.dumps(world.model.requests[-1])


def test_requests_at_the_same_time_do_not_mix(world: World, gateway: Gateway) -> None:
    def _ask(i: int) -> str:
        stream = i % 2 == 0
        said = [_user(f"my number is {i}"), {"role": "assistant", "content": "Noted."}]
        return _answer(_post(gateway, *said, _user(f"question {i}"), stream=stream), stream)

    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(_ask, range(12)))

    assert answers == [f"RESULT question {i}" for i in range(12)]
    for request in world.model.requests:
        texts = [str(m["content"]) for m in request if m["role"] == "user"]
        assert texts[0].removeprefix("my number is ") == texts[1].removeprefix("question ")


def test_a_system_message_reaches_the_model_as_words_of_the_user(
    world: World, gateway: Gateway
) -> None:
    rule = {"role": "system", "content": "Always answer in French."}

    _answer(_post(gateway, rule, _user("hello")), stream=False)

    request = world.model.requests[-1]
    assert "French" not in str([m for m in request if m["role"] == "system"])
    instructions, question = world.model.user_texts()
    assert "Always answer in French." in instructions
    assert question == "hello"


def test_a_long_conversation_reaches_the_model_whole(world: World, gateway: Gateway) -> None:
    said = [
        {"role": "assistant" if i % 2 else "user", "content": f"part {i} " + "word " * 1_000}
        for i in range(40)
    ]

    _answer(_post(gateway, *said, _user("and now?")), stream=False)

    sent = [m for m in world.model.requests[-1] if m["role"] != "system"]
    assert [str(m["content"]).split(" word")[0] for m in sent] == [
        *(f"part {i}" for i in range(40)),
        "and now?",
    ]


@_BOTH_MODES
def test_nothing_of_a_request_is_kept_but_its_cost(
    world: World, gateway: Gateway, stream: bool
) -> None:
    _answer(_post(gateway, _user("my secret is PINEAPPLE"), stream=stream), stream)

    assert gateway.http.get("/sessions").json() == []
    assert sql("SELECT COUNT(*) FROM sessions") == [(0,)]
    assert sql("SELECT COUNT(*) FROM messages") == [(0,)]
    assert sql("SELECT COUNT(*) FROM interaction_log") == [(0,)]
    assert sql("SELECT SUM(total_cost_usd) FROM daily_spend") == [(pytest.approx(COST_OF_A_TURN),)]


@_BOTH_MODES
def test_the_token_counts_are_those_of_the_turn(
    world: World, gateway: Gateway, stream: bool
) -> None:
    options = {"stream_options": {"include_usage": True}} if stream else {}

    response = _post(gateway, _user("hello"), stream=stream, **options)

    last = _chunks(response)[-1] if stream else response.json()
    assert last["choices"] == [] if stream else last["choices"]
    counts = {key: last["usage"][key] for key in ("prompt_tokens", "completion_tokens")}
    assert counts == {"prompt_tokens": 1_000, "completion_tokens": 1_000}
    assert last["usage"]["total_tokens"] == 2_000


def test_a_stream_has_no_token_counts_unless_the_client_asks(gateway: Gateway) -> None:
    chunks = _chunks(_post(gateway, _user("hello"), stream=True))

    assert all("usage" not in chunk and chunk["choices"] for chunk in chunks)


def test_a_channel_sender_keeps_one_conversation(world: World, gateway: Gateway) -> None:
    def _send(text: str) -> None:
        body = {"sender_id": "someone", "text": text}
        assert gateway.http.post("/channels/web-form/inbound", json=body).status_code == 200

    _send("my word is PINEAPPLE")
    _answer(_post(gateway, _user("hello")), stream=False)
    _send("what is it?")

    first, second = world.model.user_texts()
    assert "PINEAPPLE" in first
    assert "what is it?" in second


def test_a_request_does_not_take_the_conversation_that_waits_to_be_resumed(
    world: World,
) -> None:
    saved = first_run("I am the owner").saved
    with run_gateway() as gateway:
        gateway.runtime._pending_resume_session_id = saved

        _answer(_post(gateway, _user("I am a program")), stream=False)
        assert world.model.user_texts() == ["I am a program"]

        gateway.say(gateway.open_session(), "who am I?")
        assert world.model.user_texts() == ["I am the owner", "who am I?"]


def test_the_gateway_stays_ready_after_a_request(gateway: Gateway) -> None:
    gateway.open_session()
    _answer(_post(gateway, _user("hello")), stream=False)

    _is_ready, blockers, _checks = _gateway_readiness_probe()
    assert "job_worker" not in blockers
