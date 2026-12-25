"""Tells a model's reply from a web page, an error, or other text.

A server can answer 200 OK without sending a model's reply: a network's sign-in page,
a wrong address, or a failure described in the body. Hachi must not show those as an
empty answer (BB-1354).
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, Any

import anthropic
import httpx

from hachi.core.errors import HachiError
from hachi.core.llm._provider_limits import leave_tries_to_caller
from hachi.core.security import redact_secrets

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from anthropic import MessageStream
    from anthropic.types import Message

logger = logging.getLogger(__name__)

_CHECK_ADDRESS = "Check provider.base_url and provider.kind in settings.toml"
# How many lines of an answer in an unknown format to keep, to look for a reason in it.
_KEPT_LINES = 200
# How much of what a provider says about an error to keep.
_KEPT_REASON = 300
# How the lines of an event stream begin. The last one begins a comment.
EVENT_FIELDS = ("data:", "event:", "id:", "retry:", ":")
# The status that Anthropic documents for each type of an error.
_CLAUDE_STATUSES = {
    "invalid_request_error": 400,
    "authentication_error": 401,
    "billing_error": 402,
    "permission_error": 403,
    "not_found_error": 404,
    "request_too_large": 413,
    "rate_limit_error": 429,
    "api_error": 500,
    "timeout_error": 504,
    "overloaded_error": 529,
}


class ProviderReplyError(HachiError):
    """The model's server sent no usable reply.

    Attributes:
        transient: False when the same request would fail the same way, so nothing
            repeats it. None leaves that to the caller's own rules.
        status_code: The HTTP status that the server put in the body, or None.
    """

    def __init__(
        self, detail: str, *, transient: bool | None = False, status_code: int | None = None
    ) -> None:
        super().__init__(detail, code="provider.no_usable_reply", http_status=503)
        self.transient = transient
        self.status_code = status_code


def server_of(url: httpx.URL | str) -> str:
    """Return the scheme, host, and port of *url*, without any path or credentials."""
    parsed = httpx.URL(url)
    return f"{parsed.scheme}://{parsed.netloc.decode('ascii')}"


def explain_address_mistake(exc: BaseException) -> str:
    """Return what to correct in the address that *exc* complains about, or "" if it doesn't."""
    if not isinstance(exc, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
        return ""
    return (
        f"The address of your model provider has a mistake ({str(exc).rstrip('.')}). Correct "
        "`base_url` in settings.toml. It needs an address such as http://127.0.0.1:8000/v1"
    )


def is_web_page(response: httpx.Response) -> bool:
    """Return whether *response* is a successful answer that holds a web page."""
    return response.is_success and "text/html" in response.headers.get("content-type", "").lower()


def web_page_message(server: str) -> str:
    """Say that *server* sent a web page, and what to check."""
    return (
        f"{server} sent a web page instead of a model's reply. {_CHECK_ADDRESS}, and "
        "check whether your network asks you to sign in."
    )


def raise_reported_failure(data: Mapping[str, Any], base_url: str) -> None:
    """Raise when a decoded body describes a failure instead of holding a reply.

    Args:
        data: The body, or one part of a streamed answer.
        base_url: The address that the request went to.

    Raises:
        ProviderReplyError: The body describes a failure.
    """
    reason = _reported_failure(data)
    if reason is None:
        return
    error = data["error"]
    code = error.get("code") if isinstance(error, dict) else None
    raise ProviderReplyError(
        f"{server_of(base_url)} reported an error: {reason}",
        transient=None,
        status_code=code if isinstance(code, int) else None,
    )


def read_reason(exc: Exception) -> str:
    """Return what the provider itself said about a call that failed, or "" if it said nothing."""
    if isinstance(exc, ProviderReplyError):
        return exc.detail
    body = getattr(exc, "body", None)  # The Anthropic SDK has read it already.
    response = getattr(exc, "response", None)
    if body is None and isinstance(response, httpx.Response):
        with suppress(ValueError, httpx.StreamError):
            body = json.loads(response.text)
    return _reported_failure(body) or ""


def holds_failure(text: bytes) -> bool:
    """Return whether a body, or a line of a stream, describes a failure or isn't JSON at all.

    What a model says is never taken for one, whatever words are in it.
    """
    try:
        data = json.loads(text.removeprefix(b"data:"))
    except ValueError:
        return True
    return _reported_failure(data) is not None


def raise_for_status(response: httpx.Response) -> None:
    """Raise if the answer has an error status, with its body read, which holds the reason.

    The log gets the reason, because nobody else sees it when another model answers (BB-1061).

    Raises:
        httpx.HTTPStatusError: The answer has an error status.
    """
    if response.is_error:
        response.read()
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        said = read_reason(exc) or (response.text if response.is_error else "a redirect")
        reason = redact_secrets(said.strip())[0][:_KEPT_REASON]
        server = server_of(response.request.url)
        logger.warning("%s answered with status %d: %s", server, response.status_code, reason)
        raise


def read_error(error: Mapping[str, Any]) -> str:
    """Return the message of an ``error`` object, or "" if it has none.

    A router such as OpenRouter says only that a provider failed. The provider's name and
    what it said, with secrets removed, are in ``metadata``.
    """
    message = str(error.get("message") or "").strip()
    metadata = error.get("metadata")
    if not message or not isinstance(metadata, dict):
        return message
    if name := str(metadata.get("provider_name") or "").strip():
        message += f" ({name})"
    said = metadata.get("raw")
    if not isinstance(said, str) or not said.strip():
        return message
    with suppress(ValueError):
        body = json.loads(said)
        inner = body.get("detail") or body.get("message") if isinstance(body, dict) else None
        said = inner if isinstance(inner, str) else _reported_failure(body) or said
    return f"{message}: {redact_secrets(said.strip())[0][:_KEPT_REASON]}"


def read_filter_reason(response: httpx.Response) -> str:
    """Say why a filter in front of the model stopped the request, or return "" if none did.

    Azure answers such a request with the status 400 and the code ``content_filter``. That is
    an answer like the one of a model that declines, and not a failure (BB-701).
    """
    if response.status_code == httpx.codes.BAD_REQUEST:
        with suppress(ValueError):
            body = json.loads(response.read())
            error = body.get("error") if isinstance(body, dict) else None
            if isinstance(error, dict) and error.get("code") == "content_filter":
                return str(error.get("message") or "Its content filter stopped the message.")
    return ""


def unreadable_message(server: str) -> str:
    """Say that *server* sent something in an unknown format, and what to check."""
    return f"{server} sent a reply that Hachi can't read. {_CHECK_ADDRESS}."


class StreamedReply:
    """Reads a streamed answer, and checks that it is a model's reply and not some other text."""

    def __init__(self, base_url: str) -> None:
        """Start before the first line of the answer.

        Args:
            base_url: The address that the request went to, for the errors.
        """
        self._base_url = base_url
        self._is_empty = True
        self._has_part = False
        self._has_ended = False
        self._other_lines: list[str] = []

    def read_parts(self, lines: Iterable[str]) -> Iterator[dict[str, Any]]:
        """Yield each decoded part of the answer.

        Args:
            lines: The lines of the answer, as they arrive.

        Raises:
            ProviderReplyError: A part describes a failure, the server sent something else than
                a streamed reply, or it closed the connection before the reply had ended.
        """
        for line in lines:
            self._is_empty = False
            if not self._is_event(line):
                continue
            if line[5:].strip() == "[DONE]":
                break
            part = self._read_part(line[5:])
            if part is not None:
                yield part
        self._finish()

    def _is_event(self, line: str) -> bool:
        """Return whether *line* carries a part of the answer or the end mark."""
        if line.startswith("data:"):
            self._has_ended = self._has_ended or line[5:].strip() == "[DONE]"
            return True
        is_field = line.startswith(EVENT_FIELDS)
        if line and not is_field and len(self._other_lines) < _KEPT_LINES:
            self._other_lines.append(line)
        return False

    def _read_part(self, text: str) -> dict[str, Any] | None:
        """Return one decoded part, or None when *text* isn't a JSON object."""
        try:
            part = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(part, dict):
            return None
        self._has_part = True
        raise_reported_failure(part, self._base_url)
        choices = part.get("choices")
        if choices and choices[0].get("finish_reason"):
            self._has_ended = True
        return part

    def _finish(self) -> None:
        """Check the whole answer once it has ended. One without a single line passes."""
        if self._other_lines and not self._has_part:
            raise _unreadable(self._base_url, "\n".join(self._other_lines))
        if not self._has_ended and not self._is_empty:
            raise closed_early(self._base_url)


def read_whole_message(stream: MessageStream[None], base_url: httpx.URL) -> Message:
    """Return the reply from Claude at the end of *stream*, and refuse one that just stops.

    The SDK takes it for a whole one, with half of a tool call's arguments (BB-576).

    Raises:
        ProviderReplyError: The reply never began, or doesn't say why it ended, as each
            whole one does.
    """
    try:
        message = stream.get_final_message()
    except AssertionError as exc:  # The SDK asserts that a message has begun.
        raise closed_early(base_url) from exc
    if message.stop_reason is None:
        raise closed_early(base_url)
    return message


@contextmanager
def give_errors_their_status() -> Iterator[None]:
    """Raise an error from inside Claude's stream like one that came instead of the stream.

    The SDK raises it with the status 200, with which the stream has opened (BB-809).

    Raises:
        anthropic.APIStatusError: The same error, with the status that its type stands for.
    """
    try:
        yield
    except anthropic.APIStatusError as exc:
        error = exc.body.get("error") if isinstance(exc.body, dict) else None
        status = _CLAUDE_STATUSES.get(error.get("type", "")) if isinstance(error, dict) else None
        if status is None or not exc.response.is_success:
            raise
        response = httpx.Response(status, json=exc.body, request=exc.request)
        error_type = anthropic.APIStatusError
        if status == httpx.codes.TOO_MANY_REQUESTS:
            error_type = anthropic.RateLimitError
        elif httpx.codes.is_server_error(status):
            error_type = anthropic.InternalServerError
        own = error_type(exc.message, response=response, body=exc.body)
        leave_tries_to_caller(own)  # The SDK repeats only a request that got no stream.
        raise own from exc


def explain_refusal(message: Message) -> str:
    """Return what Claude's safety checks say about why they declined, if they say it."""
    details = getattr(message, "stop_details", None)
    reason = getattr(details, "explanation", None)
    return reason if isinstance(reason, str) else ""


def closed_early(base_url: httpx.URL | str) -> ProviderReplyError:
    """Return the error for a streamed reply without the mark that ends it."""
    server = server_of(base_url)
    return ProviderReplyError(
        f"{server} closed the connection before the reply had ended.", transient=None
    )


def _unreadable(base_url: str, text: str) -> ProviderReplyError:
    """Return the error for an answer in an unknown format, with any reason *text* gives."""
    try:
        reason = _reported_failure(json.loads(text))
    except ValueError:
        reason = None
    server = server_of(base_url)
    if reason:
        return ProviderReplyError(f"{server} reported an error: {reason}")
    return ProviderReplyError(unreadable_message(server))


def _reported_failure(data: object) -> str | None:
    """Return the reason in a body such as ``{"error": {"message": "..."}}``, or None."""
    error = data.get("error") if isinstance(data, dict) else None
    if not error:
        return None
    if isinstance(error, dict):
        return read_error(error) or str(error.get("type") or "no reason given")
    return str(error)
