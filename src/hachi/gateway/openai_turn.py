"""Run one chat completion request as a turn in a session of its own.

The session opens with the conversation that the client sent, runs one turn, and closes,
also after an error and when the client hangs up. So requests share nothing, and an open
session never outlives its request (BB-412).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import anyio

from hachi.core.agent import TurnOutcome, unquote_markers, what_happened
from hachi.core.events import TEXT_STREAM, TOOL_CALL_STARTED, USAGE_UPDATED
from hachi.gateway._turn_log import REQUEST_SURFACE
from hachi.gateway.control_plane import (
    GatewayControlPlane,
    GatewayProtocolError,
    GatewayUnavailableError,
)
from hachi.gateway.openai_errors import UNANSWERED, ChatCompletionError, FailedAfterToolError

if TYPE_CHECKING:
    from hachi.core.llm import Message

logger = logging.getLogger(__name__)

_POLL_SECONDS = 0.05
_STOP_AGAIN_SECONDS = 0.1
_EVENTS_PER_READ = 500


@dataclass(frozen=True, slots=True)
class ChatTurn:
    """One chat completion request.

    Attributes:
        chat_id: Its OpenAI id.
        created: Its timestamp.
        model: The model that the client asked for.
        prompt: What to answer.
        caller_hash: The digest of the caller's token, or None without authentication.
        history: The conversation before the prompt.
        includes_usage: Whether a stream ends with the token counts.
    """

    chat_id: str
    created: int
    model: str
    prompt: str
    caller_hash: str | None
    history: tuple[Message, ...] = ()
    includes_usage: bool = False


@dataclass(frozen=True, slots=True)
class Answer:
    """The model's whole answer.

    Attributes:
        text: The answer.
        is_cut_off: Whether the model reached its output limit.
        usage: The token counts, in OpenAI's format.
    """

    text: str
    is_cut_off: bool = False
    usage: dict[str, Any] = field(default_factory=lambda: openai_usage({}))


def openai_usage(counts: dict[str, Any]) -> dict[str, Any]:
    """Return a turn's token counts in OpenAI's format, which counts cached tokens as input."""
    cached = int(counts.get("cache_read_tokens") or 0)
    written = int(counts.get("cache_creation_tokens") or 0)
    prompt = int(counts.get("input_tokens") or 0) + cached + written
    completion = int(counts.get("output_tokens") or 0)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "prompt_tokens_details": {"cached_tokens": cached},
    }


class _TurnEvents:
    """Reads each event of a turn once, and keeps what its answer needs.

    Attributes:
        has_text: Whether the model has written any text.
        has_used_tool: Whether the turn has started a tool.
        counts: The latest token counts of the turn.
    """

    def __init__(self, plane: GatewayControlPlane, session_id: str) -> None:
        self._plane = plane
        self._session_id = session_id
        self._cursor = 0
        self.has_text = False
        self.has_used_tool = False
        self.counts: dict[str, Any] = {}

    def read_text(self) -> list[str]:
        """Read the new events, and return the pieces of text in them."""
        pieces = []
        for event in self._read_new():
            payload = event.get("payload") or {}
            name = event["event_type"]
            if name == TEXT_STREAM and payload.get("text"):
                pieces.append(str(payload["text"]))
            elif name == TOOL_CALL_STARTED:
                self.has_used_tool = True
            elif name == USAGE_UPDATED:
                self.counts = payload
        self.has_text = self.has_text or bool(pieces)
        return pieces

    def _read_new(self) -> list[dict[str, Any]]:
        new: list[dict[str, Any]] = []
        while True:
            try:
                batch = self._plane.read_session_events(
                    session_id=self._session_id, after=self._cursor, limit=_EVENTS_PER_READ
                )["events"]
            except GatewayUnavailableError:  # The runtime reports no events.
                return new
            if not batch:
                return new
            self._cursor = batch[-1]["sequence"]
            new += batch


async def run_turn(
    plane: GatewayControlPlane, turn: ChatTurn, threads: anyio.CapacityLimiter | None = None
) -> AsyncGenerator[str | Answer, None]:
    """Run the turn, and yield its text as the model writes it, then the answer.

    It yields an empty string whenever there is no new text, so the caller can look whether
    the client is still there. Closing the generator stops the turn and its session.

    Args:
        plane: The control plane, which runs the turn.
        turn: The request.
        threads: The threads that turns may use. Defaults to those of the event loop.

    Raises:
        ChatCompletionError: If the turn ended without an answer, or there is no room for
            another session.
        FailedAfterToolError: From the turn's error, if the turn had used a tool.
    """
    session_id = await _open_session(plane, turn)
    events = _TurnEvents(plane, session_id)
    work = asyncio.create_task(_send(plane, session_id, turn, threads))
    is_over = False
    try:
        while not is_over:
            is_over = work.done()
            pieces = await anyio.to_thread.run_sync(events.read_text)
            for piece in pieces or [""]:
                yield piece
            await asyncio.wait({work}, timeout=_POLL_SECONDS)
        answer = _read_answer(work, events)
        if answer.text and not events.has_text:
            yield answer.text
        yield answer
    finally:
        with anyio.CancelScope(shield=True):
            if not is_over:
                await _stop(plane, session_id, work)
            await _close_session(plane, session_id)


async def _open_session(plane: GatewayControlPlane, turn: ChatTurn) -> str:
    def _open() -> str:
        created = plane.create_session(
            client_id=REQUEST_SURFACE, surface=REQUEST_SURFACE, history=turn.history
        )
        return str(created["session_id"])

    try:
        with anyio.CancelScope(shield=True):  # A session that opens has to be closed.
            session_id = await anyio.to_thread.run_sync(_open)
    except GatewayProtocolError as error:  # There is no room for another session.
        raise ChatCompletionError(str(error), http_status=503, code="too_many_sessions") from error
    return session_id


async def _send(
    plane: GatewayControlPlane,
    session_id: str,
    turn: ChatTurn,
    threads: anyio.CapacityLimiter | None,
) -> dict[str, Any]:
    def _run() -> dict[str, Any]:
        if turn.caller_hash is not None:
            plane.set_session_owner(session_id, turn.caller_hash)
        return plane.send_message(session_id=session_id, prompt=turn.prompt)

    return await anyio.to_thread.run_sync(_run, limiter=threads)


def _read_answer(work: asyncio.Task[dict[str, Any]], events: _TurnEvents) -> Answer:
    """Return the answer of a turn that is over, or raise why there is none."""
    try:
        result = work.result()
    except Exception as error:
        if events.has_used_tool:
            raise FailedAfterToolError(str(error)) from error
        raise
    outcome = TurnOutcome(result.get("outcome") or TurnOutcome.FINISHED)
    if outcome in UNANSWERED:
        status, code = UNANSWERED[outcome]
        # The notice of a spending limit says which one. The others are advice for a chat.
        is_limit = outcome is TurnOutcome.SPENDING_LIMIT
        reason = result.get("notice") if is_limit else what_happened(outcome)
        raise ChatCompletionError(str(reason), http_status=status, code=code, may_retry=False)
    text = unquote_markers(str(result.get("response") or ""))
    is_cut_off = outcome in {TurnOutcome.CUT_OFF, TurnOutcome.WINDOW_FULL}
    return Answer(text, is_cut_off, openai_usage(events.counts))


async def _stop(
    plane: GatewayControlPlane, session_id: str, work: asyncio.Task[dict[str, Any]]
) -> None:
    """Stop the turn, and wait until it has ended.

    The agent forgets a stop that arrives before its turn begins, so this repeats it.
    """
    while True:
        await anyio.to_thread.run_sync(plane.interrupt, session_id)
        done, _ = await asyncio.wait({work}, timeout=_STOP_AGAIN_SECONDS)
        if done:
            break
    if error := work.exception():
        logger.info("A chat completion ended after its client left: %s", type(error).__name__)


async def _close_session(plane: GatewayControlPlane, session_id: str) -> None:
    try:
        await anyio.to_thread.run_sync(plane.close_session, session_id)
    except Exception:  # The client has its answer. A cleanup that failed can't take it back.
        logger.warning("The session of a chat completion didn't close cleanly", exc_info=True)
