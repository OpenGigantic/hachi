"""Ask one question of a whole Hachi turn, which may search its memory with tools.

The runner starts this module as its own process on a throwaway copy of the question's
Hachi home. The turn is a real one, with two changes: the clock in the prompt shows the
question's date, and the model is offered only the tools that read memory.

Usage:
    python -m benchmarks.longmemeval.agent_worker REQUEST.json REPLY.json
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from benchmarks.longmemeval.ingest import Home, require_home
from benchmarks.longmemeval.model import (
    CachedClient,
    ReplyCache,
    Spend,
    connect_anthropic,
    prompt_tokens,
)
from hachi.core.llm import BaseLLMClient, LLMResponse, Message
from hachi.gateway.orchestrator import boot_agent

# Hachi must not see the key: its background jobs would call a model the benchmark
# doesn't count.
KEY_VARIABLE = "LONGMEMEVAL_KEY"
_MEMORY_TOOLS = frozenset(
    {"core_search_memory", "core_search_user_profile", "core_search_sessions"}
)
_SHOWN_HOME = "/home/user"
_CLOCK = re.compile(r"The current local time is: .*")


class AgentRequest(BaseModel):
    """What to ask, where Hachi's folders are, and where answers are cached."""

    home: Path
    question: str
    date: datetime
    cache: Path
    repeat: int
    offline: bool


class AgentReply(BaseModel):
    """What the turn answered and used.

    Attributes:
        text: The answer.
        tools: The memory tools it called, in order.
        prompt_tokens: The tokens of every prompt in the turn.
        output_tokens: The tokens of every reply in the turn.
        seconds: How long the model took over the turn.
        spend: What the calls cost that reached the model instead of the cache.
    """

    text: str
    tools: list[str]
    prompt_tokens: int
    output_tokens: int
    seconds: float
    spend: Spend


class MemoryTurnClient(BaseLLMClient):
    """Passes a turn's calls on, with the question's date and only the memory tools."""

    def __init__(self, client: CachedClient, request: AgentRequest) -> None:
        """Wrap ``client`` for one question."""
        self.model = client.model
        self._client = client
        self._date = request.date
        self._home = str(request.home)

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        """Change the clock and the tools, then ask the model."""
        offered = [tool for tool in tools or [] if tool["name"] in _MEMORY_TOOLS]
        dynamic = set_clock(dynamic_system or "", self._date)
        # The prompt names a file in the throwaway home, whose path is new in each run.
        # With a fixed path, a rerun sends the same request and gets the saved answer.
        system = (system_prompt or "").replace(self._home, _SHOWN_HOME)
        return self._client.generate(messages, system, offered, dynamic)


def set_clock(prompt: str, date: datetime) -> str:
    """Replace the current time in a turn's prompt.

    Raises:
        RuntimeError: When the prompt doesn't show the time exactly once.
    """
    shown = f"The current local time is: {date:%A, %Y-%m-%d %H:%M:%S}"
    changed, count = _CLOCK.subn(shown, prompt)
    if count != 1:
        raise RuntimeError(f"expected one clock in the turn's prompt, found {count}")
    return changed


def take_turn(request: AgentRequest, connect: Callable[[], BaseLLMClient] | None) -> AgentReply:
    """Boot a session, ask the question, and return the answer.

    Raises:
        RuntimeError: When Hachi's folders aren't the request's, or a model call failed.
    """
    require_home(Home(request.home))
    cache = ReplyCache(request.cache)
    client = CachedClient(cache, connect, repeat=request.repeat)
    session = boot_agent()
    session.loop.llm_client = MemoryTurnClient(client, request)
    text = session.chat(request.question)
    if client.errors:
        raise RuntimeError(f"a model call failed: {client.errors[-1]}")
    replies = [reply.response for reply in client.replies]
    return AgentReply(
        text=text,
        tools=[call.name for reply in replies for call in reply.tool_calls],
        prompt_tokens=sum(map(prompt_tokens, replies)),
        output_tokens=sum(reply.usage.output_tokens for reply in replies),
        seconds=sum(reply.seconds for reply in client.replies),
        spend=cache.spend,
    )


def main(argv: list[str]) -> int:
    """Read the request file, run it, and write the reply file."""
    request_path, reply_path = map(Path, argv)
    request = AgentRequest.model_validate_json(request_path.read_text(encoding="utf-8"))
    connect = None if request.offline else connect_anthropic(os.environ[KEY_VARIABLE])
    reply_path.write_text(take_turn(request, connect).model_dump_json(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
