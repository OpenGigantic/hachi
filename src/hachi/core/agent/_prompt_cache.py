"""What a provider's cache still holds of a prompt, for the estimate of an unfinished call.

A cache holds the start of the last prompt, up to the first part that changed. So this keeps the
size and a fingerprint of each part of that prompt, and compares them with the next one. The
size of a prompt alone doesn't tell: a shorter one can be the same conversation with less
recalled memory, and a longer one can begin with other tools (BB-594).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import takewhile
from typing import TYPE_CHECKING, Any

from hachi.core.agent._spend_guard import estimate_input_tokens
from hachi.core.llm import TokenUsage, count_to_last_question, prompt_tokens

if TYPE_CHECKING:
    from collections.abc import Mapping

# How long a provider's cache keeps a prompt that nobody sends again: Anthropic's default,
# and the least that OpenAI promises.
_CACHE_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class _Part:
    """The estimated tokens of one part of a prompt, and what tells its text from another."""

    tokens: int
    fingerprint: int


@dataclass(frozen=True, slots=True)
class _Prompt:
    """The parts of a prompt.

    ``turn`` is the text that changes with each turn, and ``asked`` counts the messages up to
    the last question.
    """

    tools: _Part
    system: _Part
    turn: _Part
    messages: tuple[_Part, ...]
    asked: int

    @property
    def tokens(self) -> int:
        parts = (self.tools, self.system, self.turn, *self.messages)
        return sum(part.tokens for part in parts)


@dataclass(frozen=True, slots=True)
class KnownCall:
    """What a call whose usage the provider reported tells about the next one.

    Attributes:
        prompt: The parts of its prompt.
        usage: What the provider said that it used.
        asked_at: When it began, on the monotonic clock.
        uses_cache: Whether the provider has reported that it caches prompts to this model.
        reports_writes: Whether it reports what it writes to its cache, as only Anthropic does.
    """

    prompt: _Prompt
    usage: TokenUsage
    asked_at: float
    uses_cache: bool
    reports_writes: bool

    @property
    def density(self) -> float:
        """How many real tokens one estimated token is, and at most one."""
        return density_of(self.usage, self.prompt.tokens)

    def expect(self, request: Mapping[str, Any], asked_at: float) -> TokenUsage:
        """Return what the prompt of the next call most likely uses, without its answer.

        Args:
            request: The keyword arguments for the client.
            asked_at: When that call began, on the monotonic clock.
        """
        prompt = _read_prompt(request)
        seen = prompt_tokens(self.usage)
        tokens = seen + round((prompt.tokens - self.prompt.tokens) * self.density)
        is_recent = asked_at - self.asked_at < _CACHE_SECONDS
        repeated = self._repeated_tokens(prompt) if self.uses_cache and is_recent else 0
        cached = min(tokens, round(seen * repeated / max(1, self.prompt.tokens)))
        return TokenUsage(
            input_tokens=0 if self.reports_writes else tokens - cached,
            cache_creation_tokens=tokens - cached if self.reports_writes else 0,
            cache_read_tokens=cached,
        )

    def _repeated_tokens(self, now: _Prompt) -> int:
        """Return the estimated tokens of the last prompt that *now* begins with too."""
        last = self.prompt
        pairs = zip(last.messages, now.messages, strict=False)
        same = [new.tokens for old, new in takewhile(lambda pair: pair[0] == pair[1], pairs)]
        # Tools and the system prompt come first. Without the first message, a summary has
        # replaced the conversation, and this errs on the high side.
        if (last.tools, last.system) != (now.tools, now.system) or not same:
            return 0
        stable = now.tools.tokens + now.system.tokens
        if not self.reports_writes:
            return stable + sum(same)  # The text of the turn follows the messages.
        if last.turn != now.turn:  # On Claude, that text follows the last question.
            return stable + sum(same[: last.asked])
        return stable + now.turn.tokens + sum(same)


def remember_call(
    request: Mapping[str, Any],
    usage: TokenUsage,
    asked_at: float,
    before: KnownCall | None = None,
) -> KnownCall:
    """Return what to keep of a call, for the estimate of the next one to the same model.

    Args:
        request: The keyword arguments for the client.
        usage: What the provider said that the call used.
        asked_at: When the call began, on the monotonic clock.
        before: What was kept of the call before it. A provider that has used its cache once
            does so again, also after a call that found nothing in it.
    """
    writes = usage.cache_creation_tokens > 0 or (before is not None and before.reports_writes)
    reads = usage.cache_read_tokens > 0 or (before is not None and before.uses_cache)
    return KnownCall(_read_prompt(request), usage, asked_at, reads or writes, writes)


def density_of(usage: TokenUsage, estimated_tokens: int) -> float:
    """Return how many real tokens one estimated token of a prompt is, and at most one."""
    return min(1.0, prompt_tokens(usage) / max(1, estimated_tokens))


def _read_prompt(request: Mapping[str, Any]) -> _Prompt:
    tools, system = request["tools"], request["system_prompt"]
    turn = request.get("dynamic_system", "")
    return _Prompt(
        tools=_Part(estimate_input_tokens([], "", tools), hash(str(tools))),
        system=_Part(estimate_input_tokens([], system, []), hash(system)),
        turn=_Part(estimate_input_tokens([], turn, []), hash(turn)),
        messages=tuple(
            _Part(
                estimate_input_tokens([message], "", []), hash((message.role, str(message.content)))
            )
            for message in request["messages"]
        ),
        asked=count_to_last_question(request["messages"]),
    )
