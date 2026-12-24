"""Pictures in a request, in the format that each provider reads (BB-774).

A tool that loads a picture writes it in the format of the provider that the chat had
then. A chat can go on with another provider, so each client converts what it finds.
"""

from __future__ import annotations

import hashlib
from collections import deque
from contextlib import closing
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import anthropic
import httpx

from hachi.core.llm._provider_reply import ProviderReplyError

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Sequence

    from hachi.core.llm._client import LLMResponse, Message

# What a provider's answer of an error is raised as.
_ERRORS = (httpx.HTTPStatusError, anthropic.APIStatusError, ProviderReplyError)
# These say what is wrong, and it isn't a picture. Any other status from 400 to 499 can mean one.
_OTHER_PROBLEMS = frozenset(
    {
        httpx.codes.UNAUTHORIZED,
        httpx.codes.PAYMENT_REQUIRED,
        httpx.codes.REQUEST_TIMEOUT,
        httpx.codes.CONFLICT,
        httpx.codes.TOO_EARLY,
        httpx.codes.TOO_MANY_REQUESTS,
    }
)
PICTURE_TOKENS = 1_600  # About what a model needs for one, whatever its size in bytes.
# prose: off
_REFUSED = (
    "[The model's provider refused this picture, so you can't see it. Say so, and don't guess "
    "what it shows. In settings.toml, the user can name a model that reads pictures under "
    "[routing.capabilities].vision.]"
)
_SET_ASIDE = (
    "[This picture is left out, because the model's provider takes only one picture at a time. "
    "Call view_image to look at it again.]"
)
_SHOWN_BELOW = "[This picture is shown again further below.]"
_SHOWN = "The picture from the tool result above:"
# prose: on


@dataclass(frozen=True)
class _Choice:
    """Which pictures of a chat a request has."""

    refused: frozenset[str] = frozenset()
    only_newest: bool = False

    def take(self, pictures: Sequence[str]) -> Sequence[str]:
        """Return the ones to show of *pictures*, which begin with the oldest."""
        kept = [picture for picture in pictures if picture not in self.refused]
        return kept[-1:] if self.only_newest else kept

    def apply(self, messages: Sequence[Message], pictures: Sequence[str]) -> list[Message]:
        """Return the messages with a note in place of each picture that is left out."""
        shown = set(self.take(pictures))
        placed: set[str] = set()

        def _find_note(url: str) -> str | None:
            picture = _digest(url)
            if picture in self.refused:
                return _REFUSED
            if picture not in shown:
                return _SET_ASIDE
            if self.only_newest and picture in placed:
                return _SHOWN_BELOW
            placed.add(picture)
            return None

        changed: deque[Message] = deque()
        for message in reversed(messages):
            content = _put_notes(message.content, _find_note)
            changed.appendleft(message.model_copy(update={"content": content}))
        return list(changed)


class PictureMemory:
    """Remembers how a model's provider takes pictures, so that a chat goes on (BB-789).

    A picture stays in the history of its chat, so one that the provider refuses would end
    every later message too. A chat has one memory for each of its models.
    """

    def __init__(self) -> None:
        self._choice = _Choice()
        self._failed: frozenset[str] = frozenset()

    def generate(
        self, messages: Sequence[Message], send: Callable[[list[Message]], LLMResponse]
    ) -> LLMResponse:
        """Send a chat, and again without the pictures that the provider refuses.

        Args:
            messages: The chat.
            send: Sends it, and raises the provider's error.
        """
        pictures = _find_pictures(messages)
        choices = self._find_choices(pictures)
        while True:
            choice = next(choices)
            try:
                response = send(choice.apply(messages, pictures))
            except _ERRORS as exc:
                if not self._is_refusal(exc, choice.take(pictures)):
                    raise
            else:
                self._keep(choice, pictures)
                return response

    def stream(
        self,
        messages: Sequence[Message],
        send: Callable[[list[Message]], Generator[str, None, LLMResponse]],
    ) -> Generator[str, None, LLMResponse]:
        """Do the same as :meth:`generate` with an answer that arrives in parts."""
        pictures = _find_pictures(messages)
        choices = self._find_choices(pictures)
        while True:
            choice = next(choices)
            has_begun = False
            try:
                with closing(send(choice.apply(messages, pictures))) as parts:
                    while True:
                        try:
                            part = next(parts)
                        except StopIteration as end:
                            self._keep(choice, pictures)
                            response: LLMResponse = end.value
                            return response
                        has_begun = True
                        yield part
            except _ERRORS as exc:
                if has_begun or not self._is_refusal(exc, choice.take(pictures)):
                    raise

    def _find_choices(self, pictures: Sequence[str]) -> Iterator[_Choice]:
        """Yield what to send, and then what to send after each refusal, at last no picture."""
        usual = self._choice
        yield usual
        shown = usual.take(pictures)
        if len(shown) > 1:
            yield replace(usual, only_newest=True)
        if shown:
            without_newest = replace(usual, refused=usual.refused | {shown[-1]})
            yield without_newest
            if without_newest.take(pictures):
                yield replace(usual, refused=usual.refused | set(pictures))

    def _is_refusal(self, exc: Exception, shown: Sequence[str]) -> bool:
        """Return whether the provider may have refused a request for the pictures in it."""
        if not shown or getattr(exc, "transient", None) is False:
            return False
        status = getattr(getattr(exc, "response", None), "status_code", None)
        status = getattr(exc, "status_code", None) or status
        if status is None or status == httpx.codes.INTERNAL_SERVER_ERROR:
            # Some servers answer a picture like that, but any failure can have the same answer.
            has_failed_before = self._failed.issuperset(shown)
            self._failed |= set(shown)
            return has_failed_before
        return httpx.codes.is_client_error(status) and status not in _OTHER_PROBLEMS

    def _keep(self, choice: _Choice, pictures: Sequence[str]) -> None:
        self._choice = choice
        self._failed -= set(choice.take(pictures))


def to_openai_messages(blocks: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return what a user message holds as OpenAI messages, the tool results first.

    A tool message can hold only text there, so the pictures of tools follow in a user
    message, after the results of all calls of the step.

    Args:
        blocks: The message in Hachi's own format, which is Anthropic's.
    """
    results: list[dict[str, Any]] = []
    texts: list[str] = []
    shown: list[str] = []
    for block in blocks:
        if block.get("type") == "tool_result":
            text, urls = _split(block.get("content", ""))
            results.append({"role": "tool", "tool_call_id": block["tool_use_id"], "content": text})
        else:
            text, urls = _split([block])
            texts += [text] if text else []
        shown += urls
    if not shown:
        return results + ([{"role": "user", "content": " ".join(texts)}] if texts else [])
    parts: list[dict[str, Any]] = [{"type": "text", "text": " ".join(texts) or _SHOWN}]
    parts += [{"type": "image_url", "image_url": {"url": url}} for url in shown]
    return [*results, {"role": "user", "content": parts}]


def to_claude_content(content: str | list[dict[str, Any]]) -> str | list[dict[str, Any]]:
    """Return the content of a message with each picture in Anthropic's format."""
    if not isinstance(content, list):
        return content
    return [_to_claude_block(block) for block in content]


def _split(content: str | list[dict[str, Any]]) -> tuple[str, list[str]]:
    """Return the text of a tool result or a message, and the addresses of its pictures."""
    if not isinstance(content, list):
        return str(content), []
    texts: list[str] = []
    urls: list[str] = []
    for block in content:
        if url := _url_of(block):
            urls.append(url)
        elif block.get("type") == "text":
            texts.append(block.get("text", ""))
    return "\n".join(texts), urls


def _url_of(block: dict[str, Any]) -> str | None:
    """Return the address of a picture in either format, which can hold the picture itself."""
    if block.get("type") == "image_url":
        return str(block["image_url"]["url"])
    if block.get("type") != "image":
        return None
    source = block["source"]
    if source["type"] == "url":
        return str(source["url"])
    return f"data:{source['media_type']};base64,{source['data']}"


def _to_claude_block(block: dict[str, Any]) -> dict[str, Any]:
    if block.get("type") == "tool_result":
        return {**block, "content": to_claude_content(block.get("content", ""))}
    if block.get("type") != "image_url":
        return block
    url = str(block["image_url"]["url"])
    kind, separator, data = url.removeprefix("data:").partition(";base64,")
    source = {"type": "base64", "media_type": kind, "data": data}
    return {"type": "image", "source": source if separator else {"type": "url", "url": url}}


def find_urls(request: Sequence[dict[str, Any]]) -> list[str]:
    """Return the addresses of the pictures in a request in OpenAI's format."""
    parts = [message["content"] for message in request if isinstance(message["content"], list)]
    return [part["image_url"]["url"] for each in parts for part in each if "image_url" in part]


def _find_pictures(messages: Sequence[Message]) -> list[str]:
    """Return the digest of each picture once, in the order in which they were last loaded."""
    found: list[str] = []

    def _note(url: str) -> None:
        found.append(_digest(url))

    for message in reversed(messages):
        _put_notes(message.content, _note)
    return list(dict.fromkeys(found))[::-1]


def _put_notes(
    content: str | list[dict[str, Any]], find_note: Callable[[str], str | None]
) -> str | list[dict[str, Any]]:
    """Return *content* with a note in place of each picture for which *find_note* has one.

    It asks for the last picture first.
    """
    if not isinstance(content, list):
        return content
    changed: deque[dict[str, Any]] = deque()
    for block in reversed(content):
        url = _url_of(block)
        note = find_note(url) if url else None
        if note:
            changed.appendleft({"type": "text", "text": note})
        elif block.get("type") == "tool_result":
            nested = _put_notes(block.get("content", ""), find_note)
            changed.appendleft({**block, "content": nested})
        else:
            changed.appendleft(block)
    return list(changed)


def _digest(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()
