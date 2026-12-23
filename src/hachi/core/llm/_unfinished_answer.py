"""Reads what had arrived of an answer that ended too early."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from hachi.core.llm._client import OpenAICompatibleClient, TokenUsage
from hachi.core.llm._provider_reply import EVENT_FIELDS
from hachi.core.llm._usage_cost import prompt_tokens

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.core.llm._request_log import LoggedRequest


@dataclass(frozen=True, slots=True)
class UnfinishedCall:
    """A call that the provider bills, and whose answer didn't arrive as a whole.

    Attributes:
        model: The model that was asked.
        written: What had arrived of its text, its thinking, and its tool arguments.
        usage: What the server had said that the prompt used, or None. Its
            ``output_tokens`` are 0 if the server hadn't counted the answer yet.
    """

    model: str
    written: str
    usage: TokenUsage | None = None


class _Function(BaseModel):
    arguments: str | None = None


class _ToolCall(BaseModel):
    function: _Function | None = None


class _Delta(BaseModel):
    """What one event adds. The last three fields are Anthropic's, the others OpenAI's."""

    content: str | None = None
    reasoning_content: str | None = None
    reasoning: str | None = None  # Another name that some servers use for the same text.
    tool_calls: list[_ToolCall] | None = None
    text: str | None = None
    thinking: str | None = None
    partial_json: str | None = None


class _Choice(BaseModel):
    delta: _Delta | None = None


class _PromptDetails(BaseModel):
    cached_tokens: int | None = None


class _Usage(BaseModel):
    """Token counts. The first three fields are OpenAI's, the others Anthropic's."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    prompt_tokens_details: _PromptDetails | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None


class _Message(BaseModel):
    usage: _Usage | None = None


class _Event(BaseModel):
    error: object = None
    choices: list[_Choice] | None = None
    delta: _Delta | None = None
    message: _Message | None = None
    usage: _Usage | None = None


def unfinished_calls(requests: Iterable[LoggedRequest]) -> list[UnfinishedCall]:
    """Return the calls among *requests* that the provider bills."""
    calls = [_read_call(request) for request in requests if request.is_billed]
    return [call for call in calls if call is not None]


def _read_call(request: LoggedRequest) -> UnfinishedCall | None:
    """Return what had arrived, or None when the server sent no part of a model's answer."""
    answer = request.answer
    events = _read_events(answer)
    if not events:
        has_other_text = bool(answer) and not answer.startswith(EVENT_FIELDS)
        return None if has_other_text else UnfinishedCall(request.model, "")
    if events[0].error:
        return None
    written = "".join(_written(event) for event in events)
    return UnfinishedCall(request.model, written, _reported_usage(events))


def _read_events(answer: str) -> list[_Event]:
    """Return the events of a stream, or the one object of an answer in one piece."""
    lines = [line for line in answer.split("\n") if line.startswith("data:")]
    events = []
    for text in [line.removeprefix("data:") for line in lines] or [answer]:
        with suppress(ValueError):  # The last event can be incomplete.
            events.append(_Event.model_validate_json(text.strip()))
    return events


def _written(event: _Event) -> str:
    delta = (event.choices[0].delta if event.choices else event.delta) or _Delta()
    calls = [call.function.arguments for call in delta.tool_calls or [] if call.function]
    thoughts = delta.thinking or delta.reasoning_content or delta.reasoning
    pieces = [thoughts, delta.content, delta.text, delta.partial_json, *calls]
    return "".join(piece for piece in pieces if piece)


def _reported_usage(events: Iterable[_Event]) -> TokenUsage | None:
    """Return the last counts that the server gave, or None when they leave out the prompt."""
    latest: dict[str, Any] = {}
    for event in events:
        if event.message and event.message.usage:
            # Claude's first event comes before the answer, so it can't have counted it.
            latest = event.message.usage.model_dump(exclude={"output_tokens"})
        if event.usage:
            latest.update(event.usage.model_dump(exclude_none=True))
    if latest.get("prompt_tokens") is not None:
        usage = OpenAICompatibleClient._usage_from_openai(latest)
    else:
        usage = TokenUsage(
            input_tokens=latest.get("input_tokens") or 0,
            output_tokens=latest.get("output_tokens") or 0,
            cache_read_tokens=latest.get("cache_read_input_tokens") or 0,
            cache_creation_tokens=latest.get("cache_creation_input_tokens") or 0,
        )
    return usage if prompt_tokens(usage) else None
