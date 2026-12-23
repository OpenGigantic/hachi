"""Keep model calls that run in the background, outside a turn, under the spending caps.

The execution loop checks the caps before each call of a turn. Titles, summaries, and fact
extraction don't go through the loop, so a client from this module checks for them (BB-368).
The calls that tools and routes make are in ``_direct_calls``.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING, Any

from hachi.core.agent._spend_guard import (
    Cap,
    daily_caps,
    reached_cap_reason,
    review_call,
    scope_of,
    session_caps,
)
from hachi.core.config import load_effective_config, read_env
from hachi.core.errors import HachiError
from hachi.core.llm import (
    BaseLLMClient,
    SpendScope,
    record_background_usage,
    today_utc_str,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.llm import CostTracker, LLMResponse, Message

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
        ledger_feature: str = "",
    ) -> None:
        """Wrap *client*, which this client then owns.

        Args:
            client: The client that sends the calls.
            read_caps: Returns the caps with what has been spent when a call is made.
            purpose: What the calls are for, as the log names it.
            scope: The session's spend scope, for the registry that prices its models.
            ledger_feature: What to record the calls as in the daily ledger. Leave it
                empty when the caller records them.
        """
        self._client = client
        self._read_caps = read_caps
        self._purpose = purpose
        self._scope = scope or SpendScope()
        self._ledger_feature = ledger_feature
        self.refusal: str | None = None

    @property
    def model(self) -> str:
        """The model that the calls use."""
        return str(getattr(self._client, "model", "unknown"))

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        """Send the call, unless it could cross a cap.

        Raises:
            SpendCapReachedError: If a cap is reached or the call could cross one.
        """
        request: dict[str, Any] = {
            "messages": messages,
            "system_prompt": system_prompt or "",
            "tools": tools or [],
            "dynamic_system": dynamic_system or "",
        }
        caps = self._read_caps()
        reason = reached_cap_reason(caps)
        refusal = review_call(self._client, request, caps, self._scope).refusal
        if reason is None and refusal is not None:
            reason = refusal.reason
        self.refusal = reason
        if reason is not None:
            raise refuse_call(self._purpose, reason)
        given = {name: value for name, value in request.items() if value}
        response = self._client.generate(**given)
        if self._ledger_feature:
            record_background_usage(self.model, response.usage, feature=self._ledger_feature)
        return response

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
    scope = scope_of(tracker)

    def _read_caps() -> tuple[Cap, ...]:
        return (*session_caps(tracker, *limits), *daily_caps(tracker, scope.daily_budget))

    return CappedClient(client, _read_caps, purpose, scope=scope, ledger_feature=ledger_feature)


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
    return CappedClient(
        client, lambda: read_saved_caps(session_id), purpose, ledger_feature=ledger_feature
    )


def read_saved_caps(session_id: str | None) -> tuple[Cap, ...]:
    """Return the saved caps with what the ledger and the session's row say was spent.

    Args:
        session_id: The session that pays, or None for only the daily cap.
    """
    from hachi.core.sessions import SessionStore

    limits = load_effective_config().limits
    daily_usd = _limit(limits.max_daily_cost_usd, "HACHI_MAX_DAILY_COST_USD")
    session_usd = _limit(limits.max_session_cost_usd, "HACHI_MAX_SESSION_COST_USD")
    session_tokens = _limit(limits.max_session_tokens, "HACHI_MAX_SESSION_TOKENS")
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


def _limit(saved: float | None, variable: str) -> float:
    """Return a cap from the settings, else from the environment, else 0 for no cap."""
    if saved is not None:
        return float(saved)
    try:
        return float(read_env(variable) or 0)
    except ValueError:
        return 0.0
