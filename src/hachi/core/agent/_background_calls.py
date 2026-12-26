"""Keep model calls that run in the background, outside a turn, under the spending caps.

The execution loop checks the caps before each call of a turn. Titles, summaries, and fact
extraction don't go through the loop, so a client from this module checks for them (BB-1368).
The calls that tools and routes make are in ``_direct_calls``.
"""

from __future__ import annotations

import logging
import sqlite3
from functools import partial
from typing import TYPE_CHECKING, Any

from hachi.core.agent._spend_guard import (
    Cap,
    Refusal,
    daily_caps,
    judge_caps,
    reached_cap_reason,
    review_call,
    scope_of,
    session_caps,
)
from hachi.core.agent._unfinished_calls import (
    TryRefusedError,
    best_estimate,
    count_unfinished_calls,
)
from hachi.core.config import load_usable_config, resolve_enforced_caps
from hachi.core.errors import HachiError
from hachi.core.llm import (
    BaseLLMClient,
    SavedPrices,
    SpendScope,
    record_background_usage,
    today_utc_str,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.llm import CostTracker, LLMResponse, LoggedRequest, Message, TokenUsage

logger = logging.getLogger(__name__)


class SpendCapReachedError(HachiError):
    """Raised instead of sending a background call that could cross a spending cap."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="llm.spend_cap", http_status=402)


def refuse_call(purpose: str, reason: str) -> SpendCapReachedError:
    """Log that a call was skipped, and return the error to raise for it."""
    line = f"Skipped {purpose}: {reason}"
    logger.warning("%s", line, extra={"activity": line})
    return SpendCapReachedError(reason)


class CappedClient(BaseLLMClient):
    """A model client that refuses a call when it could cross a spending cap.

    Attributes:
        refusal: Why the last call was refused, for code whose caller hides the error.
    """

    def __init__(
        self,
        client: BaseLLMClient,
        read_caps: Callable[[], tuple[Cap, ...]],
        purpose: str,
        *,
        scope: SpendScope | None = None,
        record: Callable[[str, TokenUsage], object] | None = None,
    ) -> None:
        """Wrap *client*, which this client then owns.

        Args:
            client: The client that sends the calls.
            read_caps: Returns the caps with what has been spent when a call is made.
            purpose: What the calls are for, as the log names it.
            scope: The spend scope of who pays, for the registry that prices the models.
                Without it, only the bundled prices count.
            record: Takes the model that answered and what the call used, also for a call
                that ended before its reply. Leave it out when the caller counts the replies.
        """
        self._client = client
        self._read_caps = read_caps
        self._purpose = purpose
        self._scope = scope or SpendScope()
        self._record = record
        self.refusal: str | None = None

    @property
    def model(self) -> str:
        """The model that the calls use."""
        return str(getattr(self._client, "model", "unknown"))

    @property
    def counts_spending(self) -> bool:
        """Whether this client counts its calls, so that code that reads a reply must not."""
        return self._record is not None

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        """Send the call, unless it could cross a cap, and check again before each request.

        Raises:
            SpendCapReachedError: If a cap is reached or the call could cross one.
        """
        request: dict[str, Any] = {
            "messages": messages,
            "system_prompt": system_prompt or "",
            "tools": tools or [],
            "dynamic_system": dynamic_system or "",
        }
        self.refusal = self._refuse(request)
        if self.refusal is not None:
            raise refuse_call(self._purpose, self.refusal)
        given = {name: value for name, value in request.items() if value}
        try:
            with count_unfinished_calls(
                self._record,
                lambda call: best_estimate(call, request),
                partial(self._refuse, request),
            ):
                response = self._client.generate(**given)
        except TryRefusedError as exc:
            self.refusal = exc.detail
            raise refuse_call(self._purpose, exc.detail) from exc
        if self._record is not None:
            self._record(response.model or self.model, response.usage)
        return response

    def _refuse(self, request: dict[str, Any], asked: LoggedRequest | None = None) -> str | None:
        """Return why *request* must not be sent, or None when it fits under every cap."""
        caps = self._read_caps()
        reached = judge_caps(caps, reached_cap_reason)
        crossed = review_call(self._client, request, caps, self._scope, asked).refusal
        refusals = [refusal for refusal in (reached, crossed) if refusal]
        if not refusals:
            return None
        # A cap that nobody can pass comes first, so a person is never asked in vain.
        refusal = self.ask(min(refusals, key=lambda each: each.can_be_passed))
        return refusal.reason if refusal else None

    def ask(self, refusal: Refusal) -> Refusal | None:
        """Return why the call must not be sent, or None if a person allows it.

        Nobody watches a background call, so this asks nobody.
        """
        return refusal

    def close(self) -> None:
        """Close the wrapped client's connections, if it holds any."""
        close = getattr(self._client, "close", None)
        if callable(close):
            close()


def cap_session_client(
    client: BaseLLMClient,
    tracker: CostTracker,
    limits: tuple[int, float],
    purpose: str,
    *,
    ledger_feature: str = "",
) -> CappedClient:
    """Keep a live session's background calls under its session and daily caps.

    Args:
        client: The client for the calls.
        tracker: The session's cost tracker, whose spend scope holds the daily budget.
        limits: The session's token cap and cost cap, where 0 means there is none.
        purpose: What the calls are for, as the log names it.
        ledger_feature: What to record the calls as in the daily ledger, for calls that
            *tracker* doesn't count.
    """
    return CappedClient(
        client,
        partial(_read_session_caps, tracker, limits),
        purpose,
        scope=scope_of(tracker),
        record=_to_ledger(ledger_feature, scope_of(tracker)),
    )


def cap_title_client(
    client: BaseLLMClient, tracker: CostTracker, limits: tuple[int, float]
) -> CappedClient:
    """Keep a live session's calls for its title under the caps, and count them in *tracker*.

    Args:
        client: The client for the calls.
        tracker: The session's cost tracker, whose spend scope holds the daily budget.
        limits: The session's token cap and cost cap, where 0 means there is none.
    """
    return CappedClient(
        client,
        partial(_read_session_caps, tracker, limits),
        "a session title",
        scope=scope_of(tracker),
        record=partial(tracker.record, feature="titling"),
    )


def _read_session_caps(tracker: CostTracker, limits: tuple[int, float]) -> tuple[Cap, ...]:
    budget = scope_of(tracker).daily_budget
    return (*session_caps(tracker, *limits), *daily_caps(tracker, budget))


def cap_job_client(
    client: BaseLLMClient, session_id: str | None, purpose: str, *, ledger_feature: str = ""
) -> CappedClient:
    """Keep a job's calls under the caps, which it reads from the settings and the database.

    A job can run in another process or after a restart, without the session's tracker.

    Args:
        client: The client for the calls.
        session_id: The session that the calls are for, or None for only the daily cap.
        purpose: What the calls are for, as the log names it.
        ledger_feature: What to record the calls as in the daily ledger. Leave it empty
            when the caller records them.
    """
    scope = SpendScope(SavedPrices())
    return CappedClient(
        client,
        lambda: read_saved_caps(session_id),
        purpose,
        scope=scope,
        record=_to_ledger(ledger_feature, scope),
    )


def _to_ledger(feature: str, scope: SpendScope) -> Callable[[str, TokenUsage], object] | None:
    """Return what counts a call in the ledger, at the price that the caps judged it by."""
    if not feature:
        return None
    return partial(record_background_usage, feature=feature, registry=scope.registry)


def read_saved_caps(session_id: str | None) -> tuple[Cap, ...]:
    """Return the saved caps with what the ledger and the session's row say was spent.

    Args:
        session_id: The session that pays, or None for only the daily cap.

    Raises:
        SettingsFileError: If Hachi can't use the settings file, so it doesn't know the caps.
    """
    from hachi.core.sessions import SessionStore

    limits = resolve_enforced_caps(load_usable_config().limits.model_dump())
    daily_usd = limits.max_daily_cost_usd or 0.0
    session_usd = limits.max_session_cost_usd or 0.0
    session_tokens = limits.max_session_tokens or 0
    if not (daily_usd or session_usd or session_tokens):
        return ()
    try:
        store = SessionStore()
        try:
            session = store.get_session(session_id or "") or {}
            spent_today = store.get_daily_spend(today_utc_str())
        finally:
            store.shutdown()  # BB-42
    except sqlite3.Error:
        logger.warning("Could not read what was spent, so no cap limits this call", exc_info=True)
        return ()
    daily = Cap("daily", "cost", daily_usd, spent_today)
    if session_id is None:
        return (daily,)
    return (
        Cap("session", "token", session_tokens, session.get("total_tokens") or 0),
        Cap("session", "cost", session_usd, session.get("total_cost_usd") or 0.0),
        daily,
    )
