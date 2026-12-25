r"""Replace lone surrogates, so that text can always be sent as UTF-8.

A surrogate is half of the pair that UTF-16 uses for a character such as an emoji. JSON
can escape one without the other (``"\ud800"``), and Python keeps it in the string, but
the string can't be encoded as UTF-8. A model request, a database write, or a JSON
response that contains one fails.

Hachi has one rule for them: a lone surrogate becomes U+FFFD (�), the character that
stands for unreadable text, and two halves that belong together become the character they
encode. All other text stays as it is. The gateway applies it to JSON request bodies,
``AgentSession.chat`` to the user's message, and the execution loop to tool results, to
what it sends to a model, and to what comes back (BB-1352).
"""

from __future__ import annotations

import codecs
from typing import TYPE_CHECKING, Any, TypedDict, TypeVar

if TYPE_CHECKING:
    from collections.abc import Generator
    from typing import Unpack

    from hachi.core.llm._client import BaseLLMClient, LLMResponse, Message

_UTF16 = "utf-16-le"
_T = TypeVar("_T")


class _RequestOptions(TypedDict, total=False):
    """The arguments of ``BaseLLMClient.generate_stream`` other than the messages."""

    system_prompt: str | None
    tools: list[dict[str, Any]] | None
    dynamic_system: str | None


def repair_text(text: str) -> str:
    """Return *text* with every lone surrogate replaced by U+FFFD."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode(_UTF16, "surrogatepass").decode(_UTF16, "replace")
    return text


def repair_json(value: _T) -> _T:
    """Return JSON-like *value* with :func:`repair_text` applied to each string and key.

    A list or dict is copied only when something in it changed, so a clean value comes
    back as the same object.
    """
    repaired: Any = value
    if isinstance(value, str):
        repaired = repair_text(value)
    elif isinstance(value, list):
        items = [repair_json(item) for item in value]
        if any(new is not old for new, old in zip(items, value, strict=True)):
            repaired = items
    elif isinstance(value, dict):
        pairs = [(repair_json(key), repair_json(item)) for key, item in value.items()]
        if any(
            new_key is not key or new is not old
            for (new_key, new), (key, old) in zip(pairs, value.items(), strict=True)
        ):
            repaired = dict(pairs)
    return repaired  # type: ignore[no-any-return]  # each branch keeps the type of value


def stream_well_formed(
    client: BaseLLMClient, *, messages: list[Message], **options: Unpack[_RequestOptions]
) -> Generator[str, None, LLMResponse | None]:
    """Call ``client.generate_stream`` without lone surrogates in the request or the reply.

    A damaged message in *messages* is repaired in place, so a history that already holds
    a lone surrogate recovers on its next turn.

    Args:
        client: The model client to call.
        messages: The conversation history.
        **options: The other arguments of ``generate_stream``.

    Yields:
        The reply's text deltas. Half a pair at the end of one waits for the next.

    Returns:
        The full response, or None when the client failed without raising.
    """
    for message in messages:
        repaired = repair_json(message.content)
        if repaired is not message.content:
            message.content = repaired
    stream = client.generate_stream(messages=messages, **repair_json(options))
    decoder = codecs.getincrementaldecoder(_UTF16)("replace")
    while True:
        try:
            delta = next(stream)
        except StopIteration as end:
            response: LLMResponse | None = end.value
            break
        yield decoder.decode(delta.encode(_UTF16, "surrogatepass"))
    if unfinished := decoder.decode(b"", final=True):
        yield unfinished
    if response is not None:
        response.content = repair_json(response.content)
        for call in response.tool_calls:
            call.name = repair_text(call.name)
            call.input = repair_json(call.input)
    return response
