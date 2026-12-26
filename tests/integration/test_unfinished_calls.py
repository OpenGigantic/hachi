"""What counts for a model call that ends before the provider says what it used."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.agent import (
    DirectSpending,
    ExecutionLoop,
    SpendCapReachedError,
    SubAgentMemory,
    ToolRegistry,
    TurnContext,
    cap_title_client,
)
from hachi.core.llm import (
    AnthropicClient,
    BaseLLMClient,
    CostTracker,
    Message,
    ModelCallStoppedError,
    OpenAICompatibleClient,
    known_pricing,
    stoppable_by,
    today_utc_str,
)
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from hachi.core.sessions import SessionStore

ONCE = RetryPolicy(max_attempts=1)
CHEAP, DEAR = "gpt-4o-mini", "gpt-4o"
CLAUDE = "claude-opus-5-6"
QUESTION = "One token has about two or three bytes. " * 100  # 4,000 bytes, 1,600 tokens at most
WORDS = "word " * 500  # 2,500 bytes, 1,000 tokens at most
PROMPT = 40_000  # What the provider says that a prompt has, in tokens.


class _Provider(ThreadingHTTPServer):
    """Speaks both model protocols, and does the next of its ``steps`` with each request."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.steps: list[Callable[[_Handler], None]] = []
        self.asked: list[str] = []
        self.ended = threading.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class _Handler(BaseHTTPRequestHandler):
    server: _Provider

    def do_POST(self) -> None:
        self.asks = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.is_claude = self.path.endswith("/messages")
        self.server.asked.append(self.asks["model"])
        step = self.server.steps.pop(0) if self.server.steps else _finish()
        step(self)

    def open(self, status: int = 200, length: int = 10_000_000) -> None:
        """Send the headers of an answer. One that ends before its *length* is broken off."""
        streams = status == 200 and self.asks.get("stream")
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream" if streams else "application/json")
        self.send_header("Content-Length", str(length))
        self.end_headers()

    def send(self, *events: dict[str, Any]) -> None:
        for event in events:
            self.wfile.write(_line(event))

    def wait(self) -> None:
        """Say nothing more until the test ends."""
        self.server.ended.wait()

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


def _line(event: dict[str, Any]) -> bytes:
    kind = f"event: {event['type']}\n" if "type" in event else ""
    return f"{kind}data: {json.dumps(event)}\n\n".encode()


def _start(cached: int, prompt: int = PROMPT) -> dict[str, Any]:
    """Claude's first event, which says what the prompt used."""
    usage = {
        "input_tokens": prompt - cached,
        "cache_read_input_tokens": cached,
        "cache_creation_input_tokens": 0,
        "output_tokens": 1,
    }
    message = {"id": "m", "type": "message", "role": "assistant", "model": "m", "content": []}
    ends = {"stop_reason": None, "stop_sequence": None}
    return {"type": "message_start", "message": {**message, **ends, "usage": usage}}


def _piece(handler: _Handler, part: str) -> list[dict[str, Any]]:
    """The events for one word, or for 2,500 bytes of thinking or of a tool call's arguments."""
    if not handler.is_claude:
        call = {"index": 0, "id": "c", "function": {"name": "write_file", "arguments": WORDS}}
        delta = {
            "word": {"content": "Noted."},
            "thinking": {"reasoning_content": WORDS},
            "arguments": {"tool_calls": [call]},
        }[part]
        return [{"choices": [{"delta": delta, "finish_reason": None}]}]
    block, delta = {
        "word": ({"type": "text", "text": ""}, {"type": "text_delta", "text": "Noted."}),
        "thinking": (
            {"type": "thinking", "thinking": "", "signature": ""},
            {"type": "thinking_delta", "thinking": WORDS},
        ),
        "arguments": (
            {"type": "tool_use", "id": "c", "name": "write_file", "input": {}},
            {"type": "input_json_delta", "partial_json": '{"text": "' + WORDS},
        ),
    }[part]
    return [
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
    ]


def _begin(*parts: str, cached: int = 0, prompt: int = PROMPT) -> Callable[[_Handler], None]:
    """Begin an answer with *parts*, and break it off."""

    def _step(handler: _Handler) -> None:
        handler.open()
        if parts and handler.is_claude:
            handler.send(_start(cached, prompt))
        for part in parts:
            handler.send(*_piece(handler, part))

    return _step


def _end_early(part: str) -> Callable[[_Handler], None]:
    """Begin an answer with *part*, and close the connection as if it were whole."""

    def _step(handler: _Handler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.send(*([_start(0)] if handler.is_claude else []), *_piece(handler, part))

    return _step


def _finish(prompt: int = PROMPT, cached: int = 0) -> Callable[[_Handler], None]:
    """Answer "Noted." for *prompt* tokens, *cached* of them from the provider's cache."""

    def _step(handler: _Handler) -> None:
        body = _claude_answer(handler) if handler.is_claude else _openai_answer(handler)
        handler.open(length=len(body))
        handler.wfile.write(body)

    def _openai_answer(handler: _Handler) -> bytes:
        details = {"cached_tokens": cached}
        usage = {"prompt_tokens": prompt, "completion_tokens": 10, "prompt_tokens_details": details}
        if not handler.asks.get("stream"):
            choice = {"message": {"content": "Noted."}}
            return json.dumps({"choices": [choice], "usage": usage}).encode()
        last = {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage}
        return b"".join(_line(event) for event in [*_piece(handler, "word"), last])

    def _claude_answer(handler: _Handler) -> bytes:
        usage = {"input_tokens": prompt, "output_tokens": 10}
        if not handler.asks.get("stream"):
            message = _start(cached)["message"]
            content = [{"type": "text", "text": "Noted."}]
            return json.dumps({**message, "content": content, "usage": usage}).encode()
        ends = {"stop_reason": "end_turn", "stop_sequence": None}
        events = [
            _start(cached),
            *_piece(handler, "word"),
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": ends, "usage": {"output_tokens": 10}},
            {"type": "message_stop"},
        ]
        return b"".join(_line(event) for event in events)

    return _step


def _fail(handler: _Handler) -> None:
    handler.open(500, length=2)
    handler.wfile.write(b"{}")


def _hang_up(handler: _Handler) -> None:
    """Close the connection without an answer."""


def _report_an_error(handler: _Handler) -> None:
    """Answer 200, and say in the first event that the model can't take the request."""
    handler.open()
    handler.send({"error": {"message": "overloaded"}})


def _stay_silent_after(act: Callable[[], object]) -> Callable[[_Handler], None]:
    """Do *act* once the request is there, and never answer it."""

    def _step(handler: _Handler) -> None:
        act()
        handler.wait()

    return _step


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Provider]:
    monkeypatch.setattr("hachi.core.agent._loop._LLM_RETRY_BASE_DELAY", 0.0)
    server = _Provider()
    thread = threading.Thread(target=server.serve_forever, args=(0.02,))
    thread.start()
    yield server
    server.ended.set()
    server.shutdown()
    thread.join()
    server.server_close()


def _openai(provider: _Provider, model: str = DEAR) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(f"{provider.url}/v1", model, api_key="k")


def _claude(provider: _Provider) -> AnthropicClient:
    return AnthropicClient("k", CLAUDE, base_url=provider.url)


both_protocols = pytest.mark.parametrize(
    "build", [_openai, _claude], ids=["openai-compatible", "anthropic"]
)


def _chain(*clients: BaseLLMClient) -> ResilientClient:
    first, *others = clients
    fallbacks = [(client, HealthRecorder("fallback", ONCE)) for client in others]
    return ResilientClient(first, ONCE, HealthRecorder("first", ONCE), fallbacks)


def _loop(client: BaseLLMClient, tracker: CostTracker) -> ExecutionLoop:
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory(), cost_tracker=tracker)
    loop.add_user_message(QUESTION)
    return loop


def _calls(tracker: CostTracker) -> dict[str, int]:
    return {model: spent.call_count for model, spent in tracker.per_model_snapshot().items()}


# The model that a call is counted under.


def test_a_stop_while_a_fallback_answers_counts_the_fallback(provider: _Provider) -> None:
    """BB-555: the first model's price was used, which can be a small part of the real one."""
    tracker = CostTracker()
    loop = _loop(_chain(_openai(provider, CHEAP), _openai(provider, DEAR)), tracker)
    provider.steps = [_fail, _stay_silent_after(loop.cancel)]

    assert loop.run() == "[CANCELLED]"
    loop.shutdown()

    assert provider.asked == [CHEAP, DEAR]
    assert _calls(tracker) == {DEAR: 1}


def test_a_stop_after_a_fallback_has_answered_counts_what_it_reported(
    provider: _Provider,
) -> None:
    """BB-555: the answer was complete, and its usage was thrown away for an estimate."""
    tracker = CostTracker()
    loop = _loop(_chain(_openai(provider, CHEAP), _openai(provider, DEAR)), tracker)
    loop.on_event = lambda name, _data=None: loop.cancel() if name == "text_delta" else None
    provider.steps = [_fail]

    assert loop.run() == "[CANCELLED] Noted."
    loop.shutdown()

    spent = tracker.per_model_snapshot()[DEAR]
    assert (spent.call_count, spent.input_tokens, spent.output_tokens) == (1, PROMPT, 10)
    assert _calls(tracker) == {DEAR: 1}


def test_an_image_counts_under_the_model_that_looked_at_it(provider: _Provider) -> None:
    """BB-555: the image tool's calls were counted under the first model of the chain."""
    tracker = CostTracker()
    client = _chain(_openai(provider, CHEAP), _openai(provider, DEAR))
    provider.steps = [_fail]

    _look(DirectSpending(tracker), client)

    assert _calls(tracker) == {DEAR: 1}


def test_a_call_outside_a_session_costs_what_the_fallback_costs(
    provider: _Provider, isolated_hachi_home: Path
) -> None:
    """BB-555: the daily ledger got the first model's price."""
    client = _chain(_openai(provider, CHEAP), _openai(provider, DEAR))
    provider.steps = [_fail]

    _look(DirectSpending(), client)

    store = SessionStore()
    spent = store.get_daily_spend(today_utc_str())
    store.shutdown()
    pricing = known_pricing(DEAR)
    assert pricing is not None
    assert spent == pytest.approx((PROMPT * pricing[0] + 10 * pricing[1]) / 1_000_000)


def _look(spending: DirectSpending, client: BaseLLMClient) -> None:
    question = [Message(role="user", content=QUESTION)]
    spending.generate(client, question, "Look.", purpose="an image analysis", feature="vision")


# Calls that nobody counted.


@both_protocols
@pytest.mark.parametrize("part", ["nothing yet", "thinking", "arguments"])
def test_each_answer_that_breaks_off_before_its_text_is_counted(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient], part: str
) -> None:
    """BB-556: three requests were billed, and none of them was counted."""
    tracker = CostTracker()
    parts = [] if part == "nothing yet" else [part]
    provider.steps = [_begin(*parts) for _ in range(3)]
    loop = _loop(build(provider), tracker)

    with pytest.raises(httpx.RemoteProtocolError):
        loop.run()
    loop.shutdown()

    spent = tracker.snapshot()
    assert (len(provider.asked), spent.call_count) == (3, 3)
    assert spent.input_tokens >= 3 * 1_600
    assert (spent.output_tokens > 0) is bool(parts)


@pytest.mark.parametrize("step", [_hang_up, _fail, _report_an_error])
def test_a_request_without_an_answer_is_not_counted(
    provider: _Provider, step: Callable[[_Handler], None]
) -> None:
    tracker = CostTracker()
    provider.steps = [step] * 3
    loop = _loop(_openai(provider), tracker)

    with pytest.raises(Exception, match=r"disconnected|500|overloaded"):
        loop.run()
    loop.shutdown()

    assert provider.asked
    assert tracker.snapshot().call_count == 0


@both_protocols
def test_a_call_that_reaches_the_wait_limit_counts_like_a_stopped_one(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient]
) -> None:
    """BB-596: the server had the whole request, and nobody counted what it may bill."""
    tracker = CostTracker()
    policy = RetryPolicy(max_attempts=1, timeout_s=0.5)
    slow = build(provider)
    fallback = (_openai(provider, CHEAP), HealthRecorder("fallback", policy))
    provider.steps = [_stay_silent_after(lambda: None)]
    chain = ResilientClient(slow, policy, HealthRecorder("first", policy), [fallback])
    loop = _loop(chain, tracker)

    assert loop.run() == "Noted."
    loop.shutdown()

    assert _calls(tracker) == {slow.model: 1, CHEAP: 1}
    assert tracker.per_model_snapshot()[slow.model].input_tokens >= 1_600


@both_protocols
def test_an_answer_that_a_second_try_replaces_is_counted_too(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient]
) -> None:
    """BB-556: only the try that worked was counted."""
    tracker = CostTracker()
    provider.steps = [_begin("thinking")]
    loop = _loop(build(provider), tracker)

    assert loop.run() == "Noted."
    loop.shutdown()

    assert (len(provider.asked), tracker.snapshot().call_count) == (2, 2)


@both_protocols
def test_a_cap_that_fits_one_try_allows_no_second_one(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient]
) -> None:
    """BB-676: the cap was checked once for a step, and three tries went out."""
    tracker = CostTracker()
    provider.steps = [_begin("thinking"), _begin("thinking")]
    loop = _loop(build(provider), tracker)
    loop.max_tokens = 8_000  # A try can use 1,600 tokens of the prompt and 4,096 of output.

    answer = loop.run()
    loop.shutdown()

    assert answer.startswith("[BUDGET LIMIT REACHED] session token cap of 8,000 tokens")
    assert (len(provider.asked), tracker.snapshot().call_count) == (1, 1)


def test_a_cap_that_fits_one_try_allows_no_fallback(provider: _Provider) -> None:
    tracker = CostTracker()
    provider.steps = [_begin("thinking")]
    loop = _loop(_chain(_openai(provider, CHEAP), _openai(provider, DEAR)), tracker)
    loop.max_tokens = 8_000

    answer = loop.run()
    loop.shutdown()

    assert "session token cap" in answer
    assert _calls(tracker) == {CHEAP: 1}


def test_a_failure_that_costs_nothing_leaves_room_for_the_next_try(provider: _Provider) -> None:
    tracker = CostTracker()
    provider.steps = [_fail]
    loop = _loop(_openai(provider), tracker)
    loop.max_tokens = 8_000

    assert loop.run() == "Noted."
    loop.shutdown()

    assert len(provider.asked) == 2


def test_the_first_model_and_its_fallback_are_both_counted(provider: _Provider) -> None:
    """BB-556: the first model had thought for a while before its connection broke."""
    tracker = CostTracker()
    provider.steps = [_begin("thinking")]
    loop = _loop(_chain(_openai(provider, CHEAP), _openai(provider, DEAR)), tracker)

    assert loop.run() == "Noted."
    loop.shutdown()

    assert _calls(tracker) == {CHEAP: 1, DEAR: 1}


@both_protocols
def test_an_answer_without_its_end_says_that_it_broke_off(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient]
) -> None:
    """BB-576: half an answer from Claude looked complete."""
    provider.steps = [_end_early("word")]
    loop = _loop(build(provider), CostTracker())

    answer = loop.run()
    loop.shutdown()

    assert answer.startswith("Noted.")
    assert "closed the connection before the reply had ended" in answer


@both_protocols
def test_a_tool_call_without_its_end_is_not_run(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient]
) -> None:
    """BB-576: the tool ran with half of its arguments, and wrote half a file."""
    written: list[str] = []
    tools = ToolRegistry()
    tools.register(
        {
            "name": "write_file",
            "description": "Write a file.",
            "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}},
        },
        lambda text="": written.append(text),
    )
    provider.steps = [_end_early("arguments")]
    tracker = CostTracker()
    loop = ExecutionLoop(build(provider), tools, SubAgentMemory(), cost_tracker=tracker)
    loop.add_user_message(QUESTION)

    assert loop.run() == "Noted."
    loop.shutdown()

    assert written == []
    assert (len(provider.asked), tracker.snapshot().call_count) == (2, 2)


@both_protocols
def test_a_stop_during_the_call_of_an_image_tool_is_counted(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient]
) -> None:
    """BB-556: the server was working on the image, and nobody counted that."""
    tracker = CostTracker()
    stop = threading.Event()
    provider.steps = [_stay_silent_after(stop.set)]

    with stoppable_by(stop), pytest.raises(ModelCallStoppedError):
        _look(DirectSpending(tracker), build(provider))

    vision = tracker.per_feature_snapshot()["vision"]
    assert (vision["call_count"], vision["input_tokens"]) == (1, 1_602)


@both_protocols
def test_an_answer_in_one_piece_that_breaks_off_is_counted_each_time(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient]
) -> None:
    """BB-556: the Anthropic SDK sends such a request again by itself."""
    tracker = CostTracker()
    provider.steps = [_begin(), _begin(), _begin()]

    with pytest.raises(Exception, match=r"[Cc]onnection"):
        _look(DirectSpending(tracker), build(provider))

    assert tracker.snapshot().call_count == len(provider.asked)


def test_a_cap_is_checked_before_each_try_of_a_call_outside_a_turn(provider: _Provider) -> None:
    """BB-676: a call for a title or for facts could go out three times under one check."""
    provider.steps = [_begin(), _begin()]
    tracker = CostTracker()
    policy = RetryPolicy(max_attempts=3, backoff_base_s=0.0)
    client = ResilientClient(_openai(provider), policy, HealthRecorder("first", policy), [])
    capped = cap_title_client(client, tracker, (8_000, 0.0))

    with pytest.raises(SpendCapReachedError, match="session token cap"):
        capped.generate([Message(role="user", content=QUESTION * 2)])

    assert (len(provider.asked), tracker.snapshot().call_count) == (1, 1)
    assert capped.refusal is not None


@both_protocols
def test_a_stop_before_the_request_is_out_costs_nothing(
    provider: _Provider, build: Callable[[_Provider], BaseLLMClient]
) -> None:
    """BB-556: a call was counted, although no server had heard of it."""
    tracker = CostTracker()
    loop = _loop(build(provider), tracker)
    loop.on_event = lambda name, _data=None: loop.cancel() if name == "thinking" else None

    assert loop.run() == "[CANCELLED]"
    loop.shutdown()

    assert provider.asked == []
    assert tracker.snapshot().call_count == 0


# How much a call that was cut off counts for.


def _costs(
    provider: _Provider, client: BaseLLMClient, *steps: Callable[[_Handler], None]
) -> list[float]:
    """Ask once for each of *steps*, stop the last answer at its first word, and return costs."""
    tracker = CostTracker()
    loop = _loop(client, tracker)
    provider.steps = list(steps)
    costs = []
    for number, _ in enumerate(steps, start=1):
        if number == len(steps):
            loop.on_event = _stop_at_the_first_word(loop)
        before = tracker.snapshot().estimated_cost_usd
        loop.run()
        costs.append(tracker.snapshot().estimated_cost_usd - before)
        loop.add_user_message("Go on.")
    loop.shutdown()
    assert tracker.snapshot().call_count == len(steps)
    return costs


def _stop_at_the_first_word(loop: ExecutionLoop) -> Callable[..., None]:
    return lambda name, _data=None: loop.cancel() if name == "text_delta" else None


def test_a_stop_in_a_long_chat_costs_about_what_a_finished_call_does(
    provider: _Provider,
) -> None:
    """BB-557: the estimate knew nothing of the provider's cache or of real token counts."""
    finish = _finish(prompt=1_000, cached=990)

    finished, stopped = _costs(provider, _openai(provider), finish, _begin("word"))

    assert stopped == pytest.approx(finished, rel=0.1)


def test_what_claude_says_at_the_start_of_an_answer_is_what_counts(provider: _Provider) -> None:
    """BB-557: Claude had said what the prompt used, and it was estimated all the same."""
    [stopped] = _costs(provider, _claude(provider), _begin("word", cached=PROMPT - 100))

    pricing = known_pricing(CLAUDE)
    assert pricing is not None
    prompt = (100 + (PROMPT - 100) * pricing[2]) * pricing[0]
    word = 3 * pricing[1]
    assert stopped * 1_000_000 == pytest.approx(prompt + word)


def _ask(loop: ExecutionLoop, recalled: str = "") -> float:
    """Ask one more question, and return what the call cost."""
    assert loop.cost_tracker is not None
    before = loop.cost_tracker.snapshot().estimated_cost_usd
    loop.add_user_message("Go on.")
    turn = TurnContext.build("t", "s", "Go on.", "Be brief.", recalled_context=recalled)
    loop.run(turn_context=turn)
    return loop.cost_tracker.snapshot().estimated_cost_usd - before


def test_a_stop_after_less_was_recalled_costs_no_more_than_the_call_before(
    provider: _Provider,
) -> None:
    """BB-594: a shorter request passed for a new conversation, which no cache holds."""
    loop = _loop(_openai(provider), CostTracker())
    provider.steps = [_finish(prompt=1_000, cached=990), _stay_silent_after(loop.cancel)]

    finished = _ask(loop, recalled="A fact from memory. " * 100)
    stopped = _ask(loop)
    loop.shutdown()

    assert 0.5 * finished < stopped < finished


def test_a_stop_after_the_tools_changed_counts_the_whole_prompt_again(
    provider: _Provider,
) -> None:
    """BB-594: tools stand first in a prompt, so the cache holds nothing that follows a new one."""
    loop = _loop(_openai(provider), CostTracker())
    provider.steps = [_finish(prompt=1_000, cached=990), _stay_silent_after(loop.cancel)]
    look = {"name": "look", "description": "Look.", "input_schema": {"type": "object"}}
    loop.registry.register(look, lambda: "")

    finished = _ask(loop)
    loop.registry.register({**look, "name": "listen"}, lambda: "")
    stopped = _ask(loop)
    loop.shutdown()

    assert stopped > 1.5 * finished


def test_what_claude_said_about_a_stopped_call_counts_for_the_next_one(
    provider: _Provider,
) -> None:
    """BB-595: only a finished call told how large the prompt is and what the cache holds."""
    loop = _loop(_claude(provider), CostTracker())
    loop.on_event = _stop_at_the_first_word(loop)
    begun = _begin("word", cached=990, prompt=1_000)
    provider.steps = [begun, _stay_silent_after(loop.cancel)]

    told = _ask(loop)
    silent = _ask(loop)
    loop.shutdown()

    assert told < silent < 3 * told
