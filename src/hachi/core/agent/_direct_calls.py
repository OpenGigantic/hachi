"""Check and count the paid calls that tools and routes make outside the model loop (BB-384)."""

from __future__ import annotations

import logging
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Literal, TypeVar

from hachi.core.agent._background_calls import (
    CappedClient,
    cap_job_client,
    read_saved_caps,
    refuse_call,
)
from hachi.core.agent._spend_guard import (
    CallEstimate,
    Cap,
    Refusal,
    crossed_cap_reason,
    daily_caps,
    judge_caps,
    reached_cap_reason,
    scope_of,
    session_caps,
    turn_caps,
    unenforced_cap_warning,
)
from hachi.core.llm import CostTracker, known_voice_cost, record_voice_usage

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.agent._safety_guards import AskBeforeGuard
    from hachi.core.llm import BaseLLMClient, LLMResponse, Message

logger = logging.getLogger(__name__)

_Result = TypeVar("_Result")
_turn: ContextVar[AskBeforeGuard | None] = ContextVar("hachi.paying_turn", default=None)


def run_for_turn(
    turn: AskBeforeGuard | None, run: Callable[..., _Result], *args: object
) -> _Result:
    """Run a tool, whose own paid calls follow the same rule as the turn that called it.

    Args:
        turn: Knows whether the turn may go over its own cost cap, and asks a person.
        run: Runs the tool on this thread.
        *args: The arguments for *run*.
    """
    token = _turn.set(turn)
    try:
        return run(*args)
    finally:
        _turn.reset(token)


def _ask_in_turn(refusal: Refusal) -> Refusal | None:
    """Return why a call must not be sent, or None if a person lets its turn go on."""
    turn = _turn.get()
    return refusal if turn is None else turn.ask_for_tool(refusal)


class _TurnClient(CappedClient):
    """Sends the model calls of a tool, whose turn can ask a person to go over its cap."""

    def ask(self, refusal: Refusal) -> Refusal | None:
        """Return why the call must not be sent, or None if a person lets the turn go on."""
        return _ask_in_turn(refusal)


@dataclass(frozen=True, slots=True)
class SpendLimits:
    """A session's spending caps, where 0 means there is none."""

    session_tokens: int = 0
    session_cost_usd: float = 0.0
    turn_tokens: int = 0
    turn_cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class SpeechCall:
    """One request to a speech server.

    Attributes:
        direction: Speech to text, or text to speech.
        model: The model that the server uses.
        units: Minutes of audio for speech to text, and characters for text to speech.
        base_url: The server's address.
    """

    direction: Literal["stt", "tts"]
    model: str
    units: float
    base_url: str = ""


@dataclass(frozen=True, slots=True)
class DirectSpending:
    """Keeps direct calls under the caps, and adds their cost to what was spent.

    Attributes:
        tracker: The tracker of the session that pays. Without one, only the saved daily
            cap applies, and the cost goes to the daily ledger.
        limits: The session's caps. The turn's cost cap doesn't count while the turn that
            called the tool may go over it.
    """

    tracker: CostTracker | None = None
    limits: SpendLimits = field(default_factory=SpendLimits)

    def generate(
        self,
        client: BaseLLMClient,
        messages: list[Message],
        system_prompt: str,
        *,
        purpose: str,
        feature: str,
    ) -> LLMResponse:
        """Send a model call and count it.

        If only the cost cap of the turn is in the way, a person can let the turn go on.

        Args:
            client: The client that sends the call.
            messages: The conversation to send.
            system_prompt: The instructions for the model.
            purpose: What the call is for, as the log names it.
            feature: What to record the call as.

        Raises:
            SpendCapReachedError: If a cap is reached or the call could cross one.
        """
        if self.tracker is None:
            saved = cap_job_client(client, None, purpose, ledger_feature=feature)
            return saved.generate(messages, system_prompt)
        record = partial(self.tracker.record, feature=feature)
        scope = scope_of(self.tracker)
        capped = _TurnClient(client, self._read_caps, purpose, scope=scope, record=record)
        return capped.generate(messages, system_prompt)

    def check_speech(self, call: SpeechCall) -> None:
        """Refuse a speech call that could cross a cap, before it is sent.

        If only the cost cap of the turn is in the way, a person can let the turn go on.

        Speech without a known price counts as $0, as a model call does, so a cost cap can't
        stop it. The log says so once per session, and for each call outside a session.

        Raises:
            SpendCapReachedError: If a cap is reached or the call would cross one.
        """
        caps = self._read_caps()
        cost_usd = known_voice_cost(call.direction, call.model, call.units)
        estimate = CallEstimate(input_tokens=0, output_tokens=0, cost_usd=cost_usd)
        refusal = judge_caps(
            caps, lambda some: reached_cap_reason(some) or crossed_cap_reason(some, estimate)
        )
        refusal = _ask_in_turn(refusal) if refusal else None
        if refusal is not None:
            raise refuse_call("speech", refusal.reason)
        warning = unenforced_cap_warning(caps, estimate, call.model, call.base_url)
        if warning and scope_of(self.tracker).claim_warning(warning):
            logger.warning("%s", warning, extra={"activity": warning})

    def record_speech(self, call: SpeechCall) -> None:
        """Count a speech call that the server answered."""
        record_voice_usage(call.direction, call.model, call.units, tracker=self.tracker)

    def _read_caps(self) -> tuple[Cap, ...]:
        if self.tracker is None:
            return read_saved_caps(None)
        limits, scope = self.limits, scope_of(self.tracker)
        if (turn := _turn.get()) is not None and turn.may_pass_cost_cap:
            limits = replace(limits, turn_cost_usd=0.0)
        start = scope.join_turn(self.tracker.snapshot())
        return (
            *session_caps(self.tracker, limits.session_tokens, limits.session_cost_usd),
            *turn_caps(
                self.tracker,
                (limits.turn_tokens, limits.turn_cost_usd),
                (start.total_tokens, start.estimated_cost_usd),
            ),
            *daily_caps(self.tracker, scope.daily_budget),
        )
