"""Answer in OpenAI's error format, so that OpenAI clients raise the right exception.

The rest of the gateway answers with an ``ErrorResponse``. The ``/v1`` routes start from the
same answer, which the app's exception handlers write, and put it in the ``error`` object
that OpenAI clients read, as a response or as an event in a stream.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any, cast

from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from hachi.core.agent import TurnOutcome
from hachi.core.errors import HachiError
from hachi.core.llm import was_given_up

if TYPE_CHECKING:
    from fastapi import Request
    from starlette.responses import Response

# The OpenAI clients send a request again after some errors, unless this header forbids it.
_DONT_RETRY = {"x-should-retry": "false"}

#: The status and the code for each way a turn can end without a whole answer. The rest are
#: answers: a finished turn, and one that a limit of the model cut off.
UNANSWERED: dict[TurnOutcome, tuple[int, str]] = {
    TurnOutcome.SPENDING_LIMIT: (429, "insufficient_quota"),
    TurnOutcome.STEP_LIMIT: (500, "step_limit"),
    TurnOutcome.TIME_LIMIT: (504, "time_limit"),
    TurnOutcome.CANCELLED: (503, "cancelled"),
    TurnOutcome.SUSPENDED: (500, "suspended"),
    TurnOutcome.EMPTY: (502, "empty_reply"),
    TurnOutcome.DECLINED: (400, "content_filter"),
    TurnOutcome.BROKEN_OFF: (502, "broken_off"),
}


class ChatCompletionError(HachiError):
    """Raised when a chat completion has no answer.

    Attributes:
        may_retry: Whether the client may send the request again by itself.
    """

    def __init__(self, detail: str, *, http_status: int, code: str, may_retry: bool = True) -> None:
        super().__init__(detail, code=code, http_status=http_status)
        self.may_retry = may_retry


class FailedAfterToolError(HachiError):
    """Raised from the error of a turn that had used a tool, so running it again isn't safe."""


async def error_response(request: Request, error: Exception) -> JSONResponse:
    """Return the gateway's answer to *error* in OpenAI's format."""
    may_retry = not isinstance(error, FailedAfterToolError)
    if isinstance(error, FailedAfterToolError) and isinstance(error.__cause__, Exception):
        error = error.__cause__
    # Hachi has waited for the provider. A client that repeats would wait all over again.
    may_retry = may_retry and not was_given_up(error)
    if isinstance(error, ChatCompletionError):
        status, headers = error.http_status, {}
        body: dict[str, Any] = {"code": error.code, "message": error.detail}
        may_retry = may_retry and error.may_retry
    else:
        answer = await _gateway_answer(request, error)
        status, headers = answer.status_code, _kept_headers(answer)
        body = json.loads(bytes(answer.body))
    return JSONResponse(
        {"error": _error_object(status, body)},
        status_code=status,
        headers=headers if may_retry else headers | _DONT_RETRY,
    )


async def error_event(request: Request, error: Exception) -> str:
    """Return the event that ends a stream with *error*, on which OpenAI clients raise."""
    answer = await error_response(request, error)
    return f"data: {bytes(answer.body).decode()}\n\n"


class OpenAIRoute(APIRoute):
    """A route whose errors are in OpenAI's format."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Return the route's handler, which answers every error itself."""
        handle = super().get_route_handler()

        async def _handle(request: Request) -> Response:
            try:
                return await handle(request)
            except Exception as error:  # The route is the boundary to an OpenAI client.
                return await error_response(request, error)

        return _handle


async def _gateway_answer(request: Request, error: Exception) -> JSONResponse:
    """Return what the app's own handler for *error* answers."""
    handlers = request.app.exception_handlers
    handler = next(handlers[kind] for kind in type(error).__mro__ if kind in handlers)
    return cast(JSONResponse, await handler(request, error))


def _kept_headers(answer: JSONResponse) -> dict[str, str]:
    """Return the headers of *answer* that don't describe its body."""
    return {k: v for k, v in answer.headers.items() if not k.startswith("content-")}


def _error_object(status: int, body: dict[str, Any]) -> dict[str, Any]:
    """Return OpenAI's error object for an answer of the gateway."""
    param = None
    message = body["message"]
    details = body.get("details") or {}
    if problems := details.get("errors"):
        # The request is malformed: name the first field that is wrong.
        param = ".".join(str(part) for part in problems[0]["loc"][1:]) or None
        message = f"{message}: {param or 'body'}: {problems[0]['msg']}"
    error = {
        "message": message,
        "type": _error_type(status, body["code"]),
        "param": param,
        "code": body["code"],
    }
    return error | {"details": details} if details else error


def _error_type(status: int, code: str) -> str:
    if code == "insufficient_quota":
        return code
    if status >= 500:
        return "server_error"
    known = {401: "authentication_error", 403: "permission_error", 429: "rate_limit_error"}
    return known.get(status, "invalid_request_error")
