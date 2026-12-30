"""Pictures in a request, in the format that each provider reads (BB-774).

A tool that loads a picture writes it in the format of the provider that the chat had
then. A chat can go on with another provider, so each client converts what it finds.
"""

from __future__ import annotations

import hashlib
from collections import deque
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, NoReturn
from weakref import WeakValueDictionary, ref

import anthropic
import httpx

from hachi.core.llm._provider_limits import read_status
from hachi.core.llm._provider_reply import ProviderReplyError, read_reason

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Mapping, Sequence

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
# Some servers answer a picture like that, but any failure can have the same answer.
_UNCLEAR = frozenset({None, httpx.codes.INTERNAL_SERVER_ERROR})
PICTURE_TOKENS = 1_600  # About what a model needs for one, whatever its size in bytes.
_MOST_REASON_CHARS = 200
# prose: off
_REFUSED = (
    "[The model's provider refused this picture, so you can't see it.{reason} Say so, and don't "
    "guess what it shows. In settings.toml, the user can name a model that reads pictures under "
    "[routing.capabilities].vision.]"
)
_REFUSED_WITH_OTHERS = (
    "[This picture is left out, because the model's provider refused a request with it and "
    "others. Call view_image to look at it again.]"
)
_ONE_AT_A_TIME = (
    "[This picture is left out, because the model's provider takes only one picture at a time. "
    "Call view_image to look at it again.]"
)
_SHOWN_BELOW = "[This picture is shown again further below.]"
_SHOWN = "The picture from the tool result above:"
# prose: on

_required: ContextVar[bool] = ContextVar("hachi.pictures_required", default=False)


class PictureRefusedError(ProviderReplyError):
    """A model's provider doesn't take a picture that the call can't do without.

    Args:
        reason: What the provider said.
        is_clear: Whether it said that the request is wrong. Some servers answer a picture
            with a failure that any request can have.
    """

    def __init__(self, reason: str = "", *, is_clear: bool = True) -> None:
        what = "refused a picture" if is_clear else "failed twice with a picture"
        super().__init__(f"The model's provider {what}.{_quote(reason)}")


@contextmanager
def require_pictures(*, required: bool = True) -> Iterator[None]:
    """Raise ``PictureRefusedError`` inside this block instead of leaving a picture out.

    The caller can then ask another model, which may take the picture.

    Args:
        required: Whether this block requires them. An outer block still does without it.
    """
    token = _required.set(required or _required.get())
    try:
        yield
    finally:
        _required.reset(token)


def pictures_are_required() -> bool:
    """Return whether this runs inside ``require_pictures``."""
    return _required.get()


@dataclass(frozen=True)
class _Choice:
    """Which pictures of a chat a request leaves out.

    Attributes:
        refused: The ones that the provider refused, with what it said.
        resting: The same for a while, because nothing proves that they are the reason.
        aside: The ones that it refused only together with others, with the note about them.
    """

    refused: Mapping[str, str] = field(default_factory=dict)
    resting: Mapping[str, str] = field(default_factory=dict)
    aside: Mapping[str, str] = field(default_factory=dict)

    def forget(self, loaded: Sequence[str]) -> _Choice:
        """Return the choice that gives the resting pictures and the *loaded* ones another try."""
        refused = {each: why for each, why in self.refused.items() if each not in loaded}
        aside = {each: note for each, note in self.aside.items() if each not in loaded}
        return _Choice(refused=refused, aside=aside)

    def take(self, pictures: Sequence[str]) -> Sequence[str]:
        """Return the ones to show of *pictures*, in the same order."""
        hidden = {*self.refused, *self.resting, *self.aside}
        return [picture for picture in pictures if picture not in hidden]

    def apply(self, messages: Sequence[Message]) -> list[Message]:
        """Return the messages with a note in place of each picture that is left out."""
        reasons = {**self.refused, **self.resting}
        placed: set[str] = set()

        def _find_note(url: str) -> str | None:
            picture = _digest(url)
            if picture in reasons:
                return _REFUSED.replace("{reason}", _quote(reasons[picture]))
            if picture in self.aside:
                return self.aside[picture]
            if self.aside and picture in placed:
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

    Only a proof counts for the rest of the chat: the provider refused the picture alone with
    a client error, and answered without it. After any other failure, a picture is left out
    until the next message at most, and only if the provider never answered with it (BB-805).
    A picture that is loaded again always gets another try.

    A refusal inside ``require_pictures`` proves nothing, because the model wasn't asked
    without the picture. It could be about the credit of the account. So it only keeps the
    model from being asked again for the same message (BB-821).
    """

    def __init__(self) -> None:
        # What was proven, and what the next request for the same message begins with.
        self._usual = self._now = _Choice()
        # The pictures that the provider refused for that message inside ``require_pictures``,
        # and what builds the error. The error itself would keep the message in memory. Several
        # chats can look at pictures at the same time, so it says which ones it is about.
        self._turned_down: tuple[frozenset[str], Callable[[], PictureRefusedError]] | None = None
        # The last message of the person.
        self._asked: ref[Message] | None = None
        # The pictures of each request that was answered, unless another one had them all.
        self._answered: list[frozenset[str]] = [frozenset()]
        self._doubted: frozenset[str] = frozenset()
        # The messages whose pictures were noted as loaded, by their id, while they exist.
        self._carriers: WeakValueDictionary[int, Message] = WeakValueDictionary()

    def takes(self, messages: Sequence[Message]) -> bool:
        """Return whether a request has every picture of the chat, as far as is known."""
        return self._find_refusal(self._read(messages)) is None

    def generate(
        self, messages: Sequence[Message], send: Callable[[list[Message]], LLMResponse]
    ) -> LLMResponse:
        """Send a chat, and again without the pictures that the provider refuses.

        Args:
            messages: The chat.
            send: Sends it, and raises the provider's error.

        Raises:
            PictureRefusedError: It refuses one inside ``require_pictures``.
        """
        pictures = self._begin(messages)
        choice = self._now
        while True:
            try:
                response = send(choice.apply(messages))
            except _ERRORS as exc:
                choice = self._leave_out(choice, pictures, exc)
            else:
                self._learn(choice, pictures)
                return response

    def stream(
        self,
        messages: Sequence[Message],
        send: Callable[[list[Message]], Generator[str, None, LLMResponse]],
    ) -> Generator[str, None, LLMResponse]:
        """Do the same as :meth:`generate` with an answer that arrives in parts."""
        pictures = self._begin(messages)
        choice = self._now
        while True:
            has_begun = False
            try:
                with closing(send(choice.apply(messages))) as parts:
                    while True:
                        try:
                            part = next(parts)
                        except StopIteration as end:
                            self._learn(choice, pictures)
                            response: LLMResponse = end.value
                            return response
                        has_begun = True
                        yield part
            except _ERRORS as exc:
                if has_begun:
                    raise
                choice = self._leave_out(choice, pictures, exc)

    def _begin(self, messages: Sequence[Message]) -> list[str]:
        """Return the pictures of a chat, and refuse it if the caller requires a hidden one."""
        pictures = self._read(messages)
        refusal = self._find_refusal(pictures)
        if _required.get() and refusal is not None:
            raise refusal
        return pictures

    def _find_refusal(self, pictures: Sequence[str]) -> PictureRefusedError | None:
        """Return why the provider doesn't take all *pictures*, or None if it may take them."""
        turned_down = self._turned_down
        if turned_down is not None and turned_down[0].issubset(pictures):
            return turned_down[1]()
        if len(self._now.take(pictures)) == len(pictures):
            return None
        reasons = {**self._now.refused, **self._now.resting}
        return PictureRefusedError(next(reversed(reasons.values()), ""))

    def _read(self, messages: Sequence[Message]) -> list[str]:
        """Return each picture of a chat once, in the order in which they were last loaded.

        With a new message of the person, only what was proven still counts, and loading a
        picture again gives that one another try. Each message that brings pictures loads
        them, so a call of ``view_image`` does too, which is a chat of its own (BB-820).
        """
        asked = next(filter(_is_from_person, reversed(messages)), None)
        if asked is not None and (self._asked is None or self._asked() is not asked):
            self._asked = ref(asked)
            self._now, self._turned_down = self._usual, None
        loaded: list[str] = []
        again: list[str] = []
        for message in messages:
            pictures = _find_pictures(message)
            loaded += pictures
            if pictures and self._carriers.get(id(message)) is not message:
                self._carriers[id(message)] = message
                again += pictures
        if again:
            self._usual, self._now = self._usual.forget(again), self._now.forget(again)
            self._turned_down = None
        return list(dict.fromkeys(reversed(loaded)))[::-1]

    def _learn(self, choice: _Choice, pictures: Sequence[str]) -> None:
        """Remember that the provider answered."""
        shown = choice.take(pictures)
        if not self._has_answered(shown):
            self._answered.append(frozenset(shown))
        self._doubted -= set(shown)
        self._now, self._turned_down = choice, None
        self._usual = replace(choice, resting={})

    def _has_answered(self, shown: Sequence[str]) -> bool:
        return any(each.issuperset(shown) for each in self._answered)

    def _leave_out(self, choice: _Choice, pictures: Sequence[str], exc: Exception) -> _Choice:
        """Return what to send after a failure.

        Raises:
            Exception: *exc* itself, if the pictures aren't its reason.
            PictureRefusedError: They are, and the caller requires them.
        """
        is_refusal = _is_refusal(exc)
        if is_refusal and not choice.take(pictures):
            self._now = self._usual  # The request itself is wrong, so nothing is known.
            raise exc
        if is_refusal and _required.get():
            self._turn_down(choice.take(pictures), exc, is_clear=True)
        after = self._after_refusal if is_refusal else self._after_failure
        smaller = after(choice, pictures, exc)
        if smaller is None:
            # The next request goes on from here, without what a doubt has left out (BB-807).
            self._now = replace(choice, resting=self._now.resting)
            raise exc
        if _required.get():
            self._turn_down(choice.take(pictures), exc, is_clear=False)
        return smaller

    def _turn_down(self, shown: Sequence[str], exc: Exception, *, is_clear: bool) -> NoReturn:
        """Refuse the message for a caller that requires the pictures that were *shown*."""
        build = partial(PictureRefusedError, read_reason(exc), is_clear=is_clear)
        self._turned_down = frozenset(shown), build
        raise build() from exc

    def _after_refusal(
        self, choice: _Choice, pictures: Sequence[str], exc: Exception
    ) -> _Choice | None:
        """Return what to send after a client error: the newest, then the others, then none."""
        shown, reason = choice.take(pictures), read_reason(exc)
        if self._has_answered(shown):  # Such as a chat that got too long.
            self._now = replace(self._now, resting=dict.fromkeys(pictures, reason))
            return replace(choice, resting=self._now.resting)
        if len(shown) == 1:
            refused = {**choice.refused, shown[0]: reason}
            return replace(self._usual, refused=refused, resting=choice.resting)
        has_found_one = choice.refused != self._usual.refused
        others = shown if has_found_one else shown[:-1]
        unproven = [picture for picture in others if not self._has_answered([picture])]
        note = _REFUSED_WITH_OTHERS if unproven or has_found_one else _ONE_AT_A_TIME
        return replace(choice, aside={**choice.aside, **dict.fromkeys(unproven or others, note)})

    def _after_failure(
        self, choice: _Choice, pictures: Sequence[str], exc: Exception
    ) -> _Choice | None:
        """Return what to send after an error that any request can have, or None to raise it."""
        shown = choice.take(pictures)
        if getattr(exc, "transient", None) is False or read_status(exc) not in _UNCLEAR:
            return None
        if self._has_answered(shown):
            self._doubted = frozenset()  # It fails without the doubted ones too.
            return None
        known = max((each.intersection(shown) for each in reversed(self._answered)), key=len)
        new = set(shown) - known
        has_failed_before = new <= self._doubted
        self._doubted |= new
        if not has_failed_before:
            return None
        return replace(choice, resting={**choice.resting, **dict.fromkeys(new, read_reason(exc))})


def _is_refusal(exc: Exception) -> bool:
    """Return whether the provider says that something in the request is wrong."""
    status = read_status(exc)
    if getattr(exc, "transient", None) is False or status is None:
        return False
    return httpx.codes.is_client_error(status) and status not in _OTHER_PROBLEMS


def _is_from_person(message: Message) -> bool:
    """Return whether a message is from the person, and doesn't hold the results of tools."""
    if message.role != "user" or isinstance(message.content, str):
        return message.role == "user"
    return not any(block.get("type") == "tool_result" for block in message.content)


def _quote(reason: str) -> str:
    """Return a sentence with the *reason* of a refusal, or nothing without one."""
    words = " ".join(reason.split())
    cut = f"{words[:_MOST_REASON_CHARS]}..." if len(words) > _MOST_REASON_CHARS else words
    return f" The reason: {cut.rstrip('.')}." if words else ""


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


def _find_pictures(message: Message) -> list[str]:
    """Return the digest of each picture in a message, in the same order."""
    found: list[str] = []

    def _note(url: str) -> None:
        found.append(_digest(url))

    _put_notes(message.content, _note)
    return found[::-1]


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
