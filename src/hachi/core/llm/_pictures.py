"""Pictures in a request, in the format that each provider reads (BB-774).

A tool that loads a picture writes it in the format of the provider that the chat had
then. A chat can go on with another provider, so each client converts what it finds.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import Container, Sequence

# How providers answer a request with a picture that they or the model can't read.
_REFUSALS = frozenset(
    {
        httpx.codes.BAD_REQUEST,
        httpx.codes.NOT_FOUND,
        httpx.codes.UNSUPPORTED_MEDIA_TYPE,
        httpx.codes.UNPROCESSABLE_ENTITY,
    }
)
# prose: off
_LEFT_OUT = (
    "[The model's provider refused this picture, so you can't see it. Say so, and don't guess "
    "what it shows. In settings.toml, the user can name a model that reads pictures under "
    "[routing.capabilities].vision.]"
)
_SHOWN = "The picture from the tool result above:"
# prose: on


class RefusedPictures:
    """Remembers which pictures a provider refused, so that a chat goes on without them.

    A picture stays in the history of its chat, so one that the provider refuses would
    end every later message too.
    """

    def __init__(self) -> None:
        self._taken: set[str] = set()
        self._refused: set[str] = set()

    def __contains__(self, url: object) -> bool:
        return _digest(str(url)) in self._refused

    def learn(self, response: httpx.Response, payload: dict[str, Any]) -> set[str]:
        """Return the pictures that may be why a provider refused a request.

        They count as refused from now on, so the caller can build the request again
        without them, and then call :meth:`settle`.

        Args:
            response: The answer to the request.
            payload: The request.
        """
        pictures = {_digest(url) for url in _urls_in(payload["messages"])}
        if pictures and response.is_success:
            self._taken |= pictures
        if not pictures or response.status_code not in _REFUSALS:
            return set()
        doubted = pictures - self._taken
        self._refused |= doubted
        return doubted

    def settle(self, response: httpx.Response, doubted: set[str]) -> None:
        """Take a refusal back when the request fails without the *doubted* pictures too."""
        if response.is_error:
            self._refused -= doubted


def to_openai_messages(
    blocks: Sequence[dict[str, Any]], refused: Container[str]
) -> list[dict[str, Any]]:
    """Return what a user message holds as OpenAI messages, the tool results first.

    A tool message can hold only text there, so the pictures of tools follow in a user
    message, after the results of all calls of the step.

    Args:
        blocks: The message in Hachi's own format, which is Anthropic's.
        refused: The pictures to leave out.
    """
    results: list[dict[str, Any]] = []
    texts: list[str] = []
    shown: list[str] = []
    for block in blocks:
        if block.get("type") == "tool_result":
            text, urls = _split(block.get("content", ""), refused)
            results.append({"role": "tool", "tool_call_id": block["tool_use_id"], "content": text})
        else:
            text, urls = _split([block], refused)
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


def _split(content: str | list[dict[str, Any]], refused: Container[str]) -> tuple[str, list[str]]:
    """Return the text of a tool result or a message, and the addresses of its pictures."""
    if not isinstance(content, list):
        return str(content), []
    texts: list[str] = []
    urls: list[str] = []
    for block in content:
        url = _url_of(block)
        if url and url not in refused:
            urls.append(url)
        elif url:
            texts.append(_LEFT_OUT)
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


def _urls_in(messages: Sequence[dict[str, Any]]) -> list[str]:
    parts = [message["content"] for message in messages if isinstance(message["content"], list)]
    return [part["image_url"]["url"] for each in parts for part in each if "image_url" in part]


def _digest(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()
