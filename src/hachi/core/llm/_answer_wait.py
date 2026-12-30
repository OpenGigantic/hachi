"""HTTP clients that limit how long Hachi waits for a model to say something.

Before a server has sent anything, silence means that it is down, busy, or at another
address, so the wait is short and nothing repeats it. Once the server has opened its
answer, a model may think for minutes before the next word, so the wait is long (BB-1408).
"""

from __future__ import annotations

import threading
from contextlib import closing, contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

import anthropic
import httpx

from hachi.core.llm._answer_lines import split_lines
from hachi.core.llm._provider_reply import (
    ProviderReplyError,
    holds_failure,
    is_web_page,
    server_of,
    unreadable_message,
    web_page_message,
)
from hachi.core.llm._request_credentials import (
    describe_redirect,
    hide_secrets,
    read_secrets,
    without_secrets,
)
from hachi.core.llm._request_log import log_request
from hachi.core.llm._shared_tls import choose_verification
from hachi.core.llm._stop_signal import ModelCallStoppedError, make_stoppable

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from httpx._client import UseClientDefault

    from hachi.core.llm._request_log import LoggedRequest

    _Auth = (
        tuple[str | bytes, str | bytes]
        | Callable[[httpx.Request], httpx.Request]
        | httpx.Auth
        | UseClientDefault
        | None
    )

CONNECT_SECONDS = 10.0
FIRST_ANSWER_SECONDS = 60.0
# The read timeout that the Anthropic and OpenAI SDKs use.
SILENCE_SECONDS = 600.0

_caller_repeats: ContextVar[bool] = ContextVar("hachi.model_caller_repeats", default=False)


@contextmanager
def leave_waits_to_caller() -> Iterator[None]:
    """Keep the SDK from waiting inside this block, where the caller repeats a failed call.

    The SDK's wait for a busy server ends only when the time is over, also after a Stop.
    """
    token = _caller_repeats.set(True)
    try:
        yield
    finally:
        _caller_repeats.reset(token)


def waits_belong_to_caller() -> bool:
    """Return whether an outer caller waits between repeated attempts of a model call."""
    return _caller_repeats.get()


class _WatchedStream(httpx.SyncByteStream):
    """The lines of an answer. A silence in it that is too long says which server went quiet.

    An error arrives without the key of the request.
    """

    def __init__(
        self,
        response: httpx.Response,
        silence: ProviderReplyError,
        logged: LoggedRequest,
        secrets: tuple[bytes, ...],
        on_close: Callable[[], None],
    ) -> None:
        """Take over the body of *response*, which isn't compressed any more after this.

        Args:
            response: The answer, of which nothing has been read.
            silence: The error to raise when the server says nothing for too long.
            logged: Keeps the body.
            secrets: The credentials that the request had.
            on_close: Called when nobody reads the answer any more.
        """
        self._body = httpx.Response(200, headers=response.headers, stream=response.stream)
        response.headers.pop("content-encoding", None)
        self._silence = silence
        self._logged = logged
        self._secrets = secrets
        self._on_close = on_close

    def __iter__(self) -> Iterator[bytes]:
        try:
            for line in split_lines(self._keep(self._body.iter_bytes())):
                is_model_talking = line.startswith(b"data:") and not holds_failure(line)
                yield line if is_model_talking else hide_secrets(line, self._secrets)
        except httpx.ReadTimeout as exc:
            raise self._silence from exc

    def _keep(self, pieces: Iterator[bytes]) -> Iterator[bytes]:
        for piece in pieces:
            self._logged.body += piece
            yield piece

    def close(self) -> None:
        """Close the connection's side of the body."""
        try:
            self._body.close()
        finally:
            self._on_close()


class ModelHttpClient(httpx.Client):
    """An HTTP client that fails once when a model's server stays silent.

    Attributes:
        first_answer_seconds: How long a streamed request waits for the server to
            open its answer.
        error_type: The error to raise.
        streams_declare_events: Whether a streamed answer always has the event stream
            content type. Some compatible servers leave it out.
    """

    error_type: type[ProviderReplyError] = ProviderReplyError
    streams_declare_events = False

    def __init__(self, limits: httpx.Timeout, first_answer_seconds: float) -> None:
        """Set how long to wait.

        Args:
            limits: The limits for a reply that arrives in one piece.
            first_answer_seconds: The attribute of the same name.
        """
        # The Anthropic SDK's client follows redirects, unless it is told not to (BB-656).
        super().__init__(timeout=limits, follow_redirects=False, verify=choose_verification())
        make_stoppable(self)
        self.first_answer_seconds = first_answer_seconds
        self._lock = threading.RLock()
        self._answers_in_use = 0
        self._is_ending = False

    def close(self) -> None:
        """Close the connections, or let the last answer that still arrives do it.

        Another thread can be reading that answer, such as for the title of a session that
        ends, and httpcore takes no lock when it closes a connection (BB-1462).
        """
        with self._lock:
            self._is_ending = True
            if self._answers_in_use == 0:
                super().close()

    def _end_answer(self) -> None:
        with self._lock:
            self._answers_in_use -= 1
            if self._is_ending:
                self.close()

    def send(
        self,
        request: httpx.Request,
        *,
        stream: bool = False,
        auth: _Auth = httpx.USE_CLIENT_DEFAULT,
        follow_redirects: bool | UseClientDefault = httpx.USE_CLIENT_DEFAULT,
    ) -> httpx.Response:
        """Send *request* and return the answer.

        An answer with an error status arrives whole, without the key of the request.

        Args:
            request: The request to send.
            stream: Whether the caller reads the answer as it arrives.
            auth: As for ``httpx.Client.send``.
            follow_redirects: As for ``httpx.Client.send``. By default, it follows none.

        Raises:
            ProviderReplyError: The server stayed silent, sent a web page, or named another
                address.
        """
        with self._lock:
            self._answers_in_use += 1
        is_open = False
        try:
            response = self._ask(request, is_streamed=stream, auth=auth, follows=follow_redirects)
            is_open = isinstance(response.stream, _WatchedStream)
        finally:
            if not is_open:
                self._end_answer()
        return response

    def _ask(
        self,
        request: httpx.Request,
        *,
        is_streamed: bool,
        auth: _Auth,
        follows: bool | UseClientDefault,
    ) -> httpx.Response:
        """Send *request*, and return its answer whole or with a ``_WatchedStream`` to read."""
        limits = request.extensions.get("timeout", {})
        wait = limits.get("read")
        if is_streamed:
            limits["read"] = wait = self.first_answer_seconds
        elif wait is not None:
            limits["read"] = wait = max(wait, self.first_answer_seconds)
        server = server_of(request.url)
        secrets = read_secrets(request.headers)
        logged = log_request(request)
        try:
            response = super().send(request, stream=True, auth=auth, follow_redirects=follows)
            self._refuse_other_formats(response, server, is_streamed=is_streamed)
            logged.is_answered = response.is_success
            if response.is_error:
                response = without_secrets(response, secrets)
            if not is_streamed:
                with closing(response):
                    logged.body += response.read()
                if holds_failure(response.content):
                    response = without_secrets(response, secrets)
        except httpx.ReadTimeout as exc:
            logged.was_stopped = True
            raise self.error_type(_no_answer_message(server, wait)) from exc
        except (ModelCallStoppedError, KeyboardInterrupt):
            logged.was_stopped = True
            raise
        has_stream = isinstance(response.stream, httpx.SyncByteStream)
        if is_streamed and response.is_success and has_stream:
            # The transport reads this limit once, when the caller starts to read the body.
            limits["read"] = SILENCE_SECONDS
            logged.headers = response.headers
            response.stream = _WatchedStream(
                response,
                self.error_type(_stopped_message(server)),
                logged,
                secrets,
                self._end_answer,
            )
        return response

    def _refuse_other_formats(
        self, response: httpx.Response, server: str, *, is_streamed: bool
    ) -> None:
        """Close *response* and raise when it holds something else than a model's answer."""
        content_type = response.headers.get("content-type", "")
        if redirect := describe_redirect(response, server):
            response.close()
            raise self.error_type(redirect)
        if is_web_page(response):
            response.close()
            raise self.error_type(web_page_message(server))
        if (
            is_streamed
            and self.streams_declare_events
            and response.is_success
            and "text/event-stream" not in content_type
        ):
            response.close()
            raise self.error_type(unreadable_message(server))


class _AnthropicReplyError(ProviderReplyError, anthropic.AnthropicError):
    """A ``ProviderReplyError`` that the Anthropic SDK passes on without a retry."""


class AnthropicHttpClient(ModelHttpClient, anthropic.DefaultHttpxClient):
    """The SDK's own HTTP client, with the limits of ``ModelHttpClient``."""

    error_type = _AnthropicReplyError
    streams_declare_events = True

    def __init__(self, timeout: float | None) -> None:
        """Set how long to wait.

        Args:
            timeout: Seconds to wait for any answer. None waits as long as the SDK does,
                or ``FIRST_ANSWER_SECONDS`` for a streamed answer to open.
        """
        limits = httpx.Timeout(timeout or SILENCE_SECONDS, connect=CONNECT_SECONDS)
        super().__init__(limits, timeout or FIRST_ANSWER_SECONDS)

    def send(
        self,
        request: httpx.Request,
        *,
        stream: bool = False,
        auth: _Auth = httpx.USE_CLIENT_DEFAULT,
        follow_redirects: bool | UseClientDefault = httpx.USE_CLIENT_DEFAULT,
    ) -> httpx.Response:
        """Send *request*, and keep the SDK from a wait that no Stop can end.

        The loop repeats a stream itself, and so does who calls inside
        ``leave_waits_to_caller``. The SDK would sleep for as long as the server asks.
        """
        response = super().send(
            request, stream=stream, auth=auth, follow_redirects=follow_redirects
        )
        is_repeated = stream or _caller_repeats.get()
        asks = "retry-after" in response.headers or "retry-after-ms" in response.headers
        if is_repeated and (response.status_code == 429 or asks):
            response.headers["x-should-retry"] = "false"
        return response


def limit_first_answer(client: object, seconds: float) -> None:
    """Set how long *client* waits for its server to open an answer.

    A client without a ``ModelHttpClient`` keeps its own limits.

    Args:
        client: A model client.
        seconds: The ``routing.resilience.timeout_s`` setting. Zero or less changes nothing.
    """
    http = getattr(client, "_http", None)
    if isinstance(http, ModelHttpClient) and seconds > 0:
        http.first_answer_seconds = seconds


def _no_answer_message(server: str, seconds: float | None) -> str:
    return (
        f"{server} did not start answering within {seconds or 0:g} seconds. Check that the "
        "server is running and that provider.base_url in settings.toml is right. If the "
        "model needs longer to start, raise routing.resilience.timeout_s."
    )


def _stopped_message(server: str) -> str:
    return (
        f"{server} opened its answer and then sent nothing for {SILENCE_SECONDS / 60:g} "
        "minutes. Run the task again, or choose another model."
    )
