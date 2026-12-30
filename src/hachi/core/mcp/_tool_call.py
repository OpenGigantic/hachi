"""What can come of a request to an MCP server, besides its answer."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar

from hachi.core.errors import MCPError

if TYPE_CHECKING:
    from collections.abc import Callable

T = TypeVar("T")


class SessionEndedError(MCPError):
    """The server no longer knows the session that a request belongs to.

    It didn't run the request, so sending it again in a new session is safe.
    """


class ToolFailedError(MCPError):
    """The tool ran, and the server marked its answer as a failure (``isError``)."""


def in_session(request: Callable[[], T], start_session: Callable[[], None]) -> T:
    """Return what *request* returns, in a new session if the server has ended this one.

    Args:
        request: Sends one request to the server.
        start_session: Starts a new session, unless another thread already has.

    Raises:
        SessionEndedError: If the server doesn't know the new session either.
    """
    try:
        return request()
    except SessionEndedError:
        start_session()
        return request()


def answer_or_failure(
    call: Callable[[], str], start_session: Callable[[], None]
) -> str | ToolFailedError:
    """Return a tool's answer, or the failure that the tool itself reported.

    The failure is returned and not raised, because the server that reports it works. A
    raised one would count against the server's health.
    """
    try:
        return in_session(call, start_session)
    except ToolFailedError as failure:
        return failure
