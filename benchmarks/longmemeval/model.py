"""The model client of the benchmark: every answer is cached by its request.

An interrupted run picks up where it stopped, and a rerun of unchanged work calls no
model. The cache lives in one SQLite file next to the results.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hachi.core.errors import HachiError
from hachi.core.llm import AnthropicClient, BaseLLMClient, LLMResponse, Message, TokenUsage

READER_MODEL = "claude-haiku-5-5"
# Dollars per million tokens for prompts up to 100,000 tokens. Longer ones cost five
# times as much, and the guard below refuses them.
_INPUT_PRICE = 0.10
_CACHE_WRITE_PRICE = 0.125
_CACHE_READ_PRICE = 0.01
_OUTPUT_PRICE = 0.50
_MAX_PROMPT_CHARS = 300_000
_MAX_RETRIES = 8


class ModelCallError(HachiError):
    """A model call couldn't be made or isn't allowed."""

    def __init__(self, detail: str) -> None:
        """Create the error.

        Args:
            detail: What went wrong and what to do next.
        """
        super().__init__(detail, code="benchmark.model_call")


@dataclass(frozen=True, slots=True)
class Reply:
    """A model's answer, with what it cost when it was first made."""

    response: LLMResponse
    seconds: float


@dataclass(slots=True)
class Spend:
    """Running totals of the calls that reached the model.

    Attributes:
        calls: How many calls there were.
        input_tokens: Their prompt tokens, cached or not.
        output_tokens: Their reply tokens.
        dollars: What they cost at the list price.
    """

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    dollars: float = 0.0


class ReplyCache:
    """Model answers on disk, shared by the threads and processes of a run.

    Attributes:
        path: The SQLite file.
        spend: What the calls of this process cost.
    """

    def __init__(self, path: Path) -> None:
        """Open the cache, creating the file if needed."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=60)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS replies"
            " (key TEXT PRIMARY KEY, response TEXT NOT NULL, seconds REAL NOT NULL)"
        )
        self.spend = Spend()

    def read(self, key: str) -> Reply | None:
        """Return a cached reply, or None when the request was never made."""
        with self._lock:
            row = self._conn.execute(
                "SELECT response, seconds FROM replies WHERE key = ?", (key,)
            ).fetchone()
        return Reply(LLMResponse.model_validate_json(row[0]), row[1]) if row else None

    def write(self, key: str, reply: Reply) -> None:
        """Save a new reply and count what it cost."""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO replies (key, response, seconds) VALUES (?, ?, ?)",
                (key, reply.response.model_dump_json(), reply.seconds),
            )
        self.add_spend(
            Spend(
                calls=1,
                input_tokens=prompt_tokens(reply.response),
                output_tokens=reply.response.usage.output_tokens,
                dollars=price(reply.response.usage),
            )
        )

    def add_spend(self, spend: Spend) -> None:
        """Add to the totals, also for calls that another process made with this cache."""
        with self._lock:
            self.spend.calls += spend.calls
            self.spend.input_tokens += spend.input_tokens
            self.spend.output_tokens += spend.output_tokens
            self.spend.dollars += spend.dollars

    def close(self) -> None:
        """Close the file."""
        self._conn.close()


def price(usage: TokenUsage) -> float:
    """Return what a call cost in dollars at the list price."""
    return (
        usage.input_tokens * _INPUT_PRICE
        + usage.cache_creation_tokens * _CACHE_WRITE_PRICE
        + usage.cache_read_tokens * _CACHE_READ_PRICE
        + usage.output_tokens * _OUTPUT_PRICE
    ) / 1e6


def prompt_tokens(response: LLMResponse) -> int:
    """Return how many tokens the prompt had, whether or not some came from a cache."""
    usage = response.usage
    return usage.input_tokens + usage.cache_read_tokens + usage.cache_creation_tokens


class CachedClient(BaseLLMClient):
    """A model client that answers from the cache first.

    Attributes:
        model: The model's id, which Hachi reads to record spend.
        errors: The calls that failed. Hachi's extraction job reports a failed call as
            a status and goes on, so the benchmark checks this list instead of scoring
            a gap in the memory as if Hachi had left it.
        replies: Every reply this client returned, in order.
        waited: How many seconds this client's callers have waited for it.
    """

    def __init__(
        self,
        cache: ReplyCache,
        connect: Callable[[], BaseLLMClient] | None,
        *,
        model: str = READER_MODEL,
        repeat: int = 0,
    ) -> None:
        """Create a client.

        Args:
            cache: Where the replies are kept.
            connect: Returns the real client, or None to allow cached replies only.
            model: The model's id.
            repeat: Which repeat this is; each repeat asks the model again.
        """
        self.model = model
        self.errors: list[Exception] = []
        self.replies: list[Reply] = []
        self.waited = 0.0
        self._cache = cache
        self._connect = connect
        self._repeat = repeat

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        """Return the cached reply to this exact request, or ask the model."""
        started = time.perf_counter()
        request = {
            "model": self.model,
            "repeat": self._repeat,
            "messages": [message.model_dump() for message in messages],
            "system": system_prompt,
            "tools": tools,
            "dynamic": dynamic_system,
        }
        text = json.dumps(request, sort_keys=True)
        key = hashlib.sha256(text.encode()).hexdigest()
        reply = self._cache.read(key)
        if reply is None:
            try:
                reply = self._ask(text, messages, system_prompt, tools, dynamic_system)
            except Exception as exc:
                self.errors.append(exc)
                raise
            self._cache.write(key, reply)
        self.replies.append(reply)
        self.waited += time.perf_counter() - started
        return reply.response

    def _ask(
        self,
        text: str,
        messages: list[Message],
        system_prompt: str | None,
        tools: list[dict[str, Any]] | None,
        dynamic_system: str | None,
    ) -> Reply:
        if self._connect is None:
            raise ModelCallError("this reply isn't cached; run again without --offline")
        if len(text) > _MAX_PROMPT_CHARS:
            raise ModelCallError(f"the prompt has {len(text)} characters, over the price limit")
        started = time.perf_counter()
        response = self._connect().generate(messages, system_prompt, tools, dynamic_system)
        return Reply(response, time.perf_counter() - started)


def connect_anthropic(api_key: str) -> Callable[[], BaseLLMClient]:
    """Return a function that hands out one shared Anthropic client, as Hachi builds it."""
    client = AnthropicClient(api_key=api_key, model=READER_MODEL, timeout=90.0)
    # Hundreds of calls run at once, so wait out rate limits longer than Hachi does.
    client.client = client.client.with_options(max_retries=_MAX_RETRIES)
    return lambda: client
