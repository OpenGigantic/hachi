"""Decide whether a model call could cross a spending cap, before the call is sent.

The functions are pure: the execution loop passes in the caps and what has been spent,
and gets back the reason to refuse the call, or ``None``.
"""

from __future__ import annotations

import ipaddress
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from hachi.core.llm import (
    SpendScope,
    TokenUsage,
    UnconfiguredLLMClient,
    has_logged_requests,
    known_pricing,
)
from hachi.core.security import ip_is_public
from hachi.core.sessions import RESUMED_TASK

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from hachi.core.agent._turn_context import TurnContext
    from hachi.core.llm import (
        BaseLLMClient,
        CostSnapshot,
        CostTracker,
        DailyBudget,
        LoggedRequest,
        Message,
    )

# A cap needs an estimate that errs high, so this doesn't use og_engine's
# ``estimate_tokens`` (about four characters per token). Real claude-haiku-5-5 calls
# billed about 2.6 bytes per token of English prompt and tool schema. Counting bytes
# also covers scripts such as Devanagari and Chinese, at three bytes per character.
_BYTES_PER_TOKEN = 2.5

# The most that Claude bills for one image, which depends on its size in pixels. Its
# base64 text would count as hundreds of thousands of tokens.
_IMAGE_TOKENS = 4_784

# The most that Claude adds to a request that has tools, for its own instructions.
_TOOL_USE_TOKENS = 675

_OLLAMA_PORT = 11434


@dataclass(frozen=True, slots=True)
class Cap:
    """One spending cap, and what already counts toward it.

    Attributes:
        period: What the cap covers.
        unit: Whether ``limit`` and ``spent`` are USD or tokens.
        limit: The cap, where 0 means there is none.
        spent: What has been used so far in the period.
    """

    period: Literal["session", "turn", "daily"]
    unit: Literal["cost", "token"]
    limit: float
    spent: float

    @property
    def setting(self) -> str:
        """The setting that changes this cap."""
        return f"limits.max_{self.period}_{'cost_usd' if self.unit == 'cost' else 'tokens'}"

    @property
    def can_be_passed(self) -> bool:
        """Whether a person can let the running turn go on over this cap."""
        return self.period == "turn" and self.unit == "cost"


@dataclass(frozen=True, slots=True)
class CallEstimate:
    """The most that one model call could use.

    Attributes:
        input_tokens: Estimated size of the request.
        output_tokens: The client's output limit, or 0 when it doesn't expose one.
        cost_usd: The cost of both, or ``None`` when the model has no known price.
    """

    input_tokens: int
    output_tokens: int
    cost_usd: float | None

    @property
    def has_tokens(self) -> bool:
        """Whether token limits apply to the call, which they don't for speech."""
        return self.input_tokens + self.output_tokens > 0


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why the loop doesn't send a call.

    Attributes:
        reason: The reason, for the user.
        status: Tells the caps from the safety ceiling.
        can_be_passed: Whether a person can let the turn go on in spite of it.
    """

    reason: str
    status: Literal["cap", "safety_ceiling"] = "cap"
    can_be_passed: bool = False


@dataclass(frozen=True, slots=True)
class CallReview:
    """What the caps say about a call: why to refuse it, and what the user should know."""

    refusal: Refusal | None = None
    warning: str | None = None


def scope_of(tracker: CostTracker | None) -> SpendScope:
    """Return the tracker's spend scope, or an empty one when it has none to share."""
    return getattr(tracker, "spend_scope", None) or SpendScope()


def session_caps(
    tracker: CostTracker | None, max_tokens: int, max_cost_usd: float
) -> tuple[Cap, ...]:
    """Return the per-session caps with what the session and its sub-agents have spent."""
    if tracker is None:
        return ()
    spent = tracker.snapshot()
    return (
        Cap("session", "token", max_tokens, spent.total_tokens),
        Cap("session", "cost", max_cost_usd, spent.estimated_cost_usd),
    )


def turn_caps(
    tracker: CostTracker | None, limits: tuple[int, float], start: tuple[int, float]
) -> tuple[Cap, ...]:
    """Return the per-turn caps with what has been spent since the turn started.

    Args:
        tracker: The session's cost tracker.
        limits: The token cap and the cost cap.
        start: The session's tokens and cost when the turn started.
    """
    if tracker is None:
        return ()
    spent = tracker.snapshot()
    return (
        Cap("turn", "token", limits[0], spent.total_tokens - start[0]),
        Cap("turn", "cost", limits[1], spent.estimated_cost_usd - start[1]),
    )


def start_turn(tracker: CostTracker, turn_context: TurnContext | None) -> CostSnapshot:
    """Start or join a turn, and return what the session had used when it began.

    Args:
        tracker: The session's cost tracker.
        turn_context: The turn's context. Only a session passes one; a sub-agent joins the
            turn that started it.
    """
    scope, spent = scope_of(tracker), tracker.snapshot()
    if turn_context is None:
        return scope.join_turn(spent)
    is_asked = not turn_context.user_input.startswith(RESUMED_TASK)
    return scope.begin_turn(spent, is_asked=is_asked)


def ceiling_reason(tracker: CostTracker | None, next_call: int, ceiling: int) -> str | None:
    """Return why the safety ceiling refuses the next call, or None while there is room.

    The ceiling needs no setting. It stops a task that goes on by itself without an end, so
    it counts from the last message of a person, who can go on with another one (BB-706).

    Args:
        tracker: The session's cost tracker.
        next_call: The most tokens that the next call can write.
        ceiling: The most fresh tokens, which leaves out those from a provider's cache.
    """
    if tracker is None:
        return None
    used = scope_of(tracker).fresh_since_request(tracker.snapshot())
    if used + next_call < ceiling:
        return None
    return (
        f"it has used {used:,} tokens since your last message, the next step can add "
        f"{next_call:,}, and the safety ceiling is {ceiling:,} tokens. "
        "Send another message to go on."
    )


def daily_caps(tracker: CostTracker | None, budget: DailyBudget | None) -> tuple[Cap, ...]:
    """Return the daily cost cap with today's spend across sessions, if one is set."""
    if tracker is None or budget is None:
        return ()
    with scope_of(tracker).saving:
        spent_usd = budget.spent_usd(tracker.snapshot().estimated_cost_usd)
    return (Cap("daily", "cost", budget.limit_usd, spent_usd),)


def review_call(
    client: BaseLLMClient,
    request: Mapping[str, Any],
    caps: Sequence[Cap],
    scope: SpendScope,
    asked: LoggedRequest | None = None,
) -> CallReview:
    """Judge a call by its worst case: the whole request plus the client's output limit.

    Args:
        client: The model client that would send the request.
        request: The keyword arguments for the client.
        caps: The session, turn, and daily caps.
        scope: The session's spend scope, for the registry that prices its models.
        asked: The request that is about to go out. A fallback asks another model than the
            client names, which can cost much more.
    """
    # An unconfigured client sends nothing; let it explain how to set up a provider.
    if not any(cap.limit > 0 for cap in caps) or isinstance(client, UnconfiguredLLMClient):
        return CallReview()
    # After a failover, ``model`` names the fallback, and the next call asks the first one again.
    model = str(getattr(client, "first_model", None) or getattr(client, "model", "unknown"))
    address = str(getattr(client, "base_url", ""))
    if asked is not None and asked.model:
        model, address = asked.model, asked.address
    input_tokens = estimate_input_tokens(**request)
    estimate = estimate_call(
        input_tokens,
        int(getattr(client, "max_tokens", 0) or 0),
        known_pricing(model, scope.registry, input_tokens),
    )
    return CallReview(
        refusal=judge_caps(caps, lambda chosen: crossed_cap_reason(chosen, estimate)),
        warning=unenforced_cap_warning(caps, estimate, model, address),
    )


def estimate_input_tokens(
    messages: Sequence[Message],
    system_prompt: str,
    tools: Sequence[dict[str, Any]],
    dynamic_system: str = "",
) -> int:
    """Estimate how many input tokens a request holds, erring on the high side."""
    system_tokens = _text_tokens(system_prompt) + _text_tokens(dynamic_system)
    tool_tokens = sum(_text_tokens(str(schema)) for schema in tools)
    if tools:
        tool_tokens += _TOOL_USE_TOKENS
    return system_tokens + tool_tokens + sum(_content_tokens(m.content) for m in messages)


def record_cut_call(
    tracker: CostTracker | None, client: BaseLLMClient, request: Mapping[str, Any], arrived: str
) -> None:
    """Count a call that a Stop or the time limit ended, for a client that logs no requests.

    ``count_unfinished_calls`` counts the requests in the log, and knows more about them.

    Args:
        tracker: Counts what the session spends, if anything does.
        client: The client that made the call.
        request: The keyword arguments for *client*, or nothing if it wasn't called yet.
        arrived: The text that had arrived.
    """
    if tracker is None or not request or has_logged_requests():
        return
    model = getattr(client, "model", "unknown")
    tracker.record(model, estimate_usage(request, arrived), feature="chat")


def estimate_usage(request: Mapping[str, Any], written: str) -> TokenUsage:
    """Return the most that a call used, from the bytes that it sent and that came back.

    Args:
        request: The keyword arguments for the client.
        written: What the model had written.
    """
    return TokenUsage(
        input_tokens=estimate_input_tokens(**request), output_tokens=_text_tokens(written)
    )


def _text_tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8", "surrogatepass")) / _BYTES_PER_TOKEN)


def _content_tokens(content: str | list[dict[str, Any]]) -> int:
    if isinstance(content, str):
        return _text_tokens(content)
    return sum(_block_tokens(block) for block in content)


def _block_tokens(block: dict[str, Any]) -> int:
    if block.get("type") in {"image", "image_url"}:  # Anthropic's and OpenAI's formats
        return _IMAGE_TOKENS
    nested = block.get("content")
    if isinstance(nested, list):  # a tool result that holds blocks of its own
        return _content_tokens(nested)
    return _text_tokens(str(block))


def estimate_call(
    input_tokens: int,
    output_tokens: int,
    pricing: tuple[float, float, float, float] | None,
) -> CallEstimate:
    """Return the worst case for a call.

    Args:
        input_tokens: Estimated size of the request.
        output_tokens: The most the model may generate.
        pricing: What ``known_pricing`` returned for the model.
    """
    cost_usd = None
    if pricing is not None:
        input_price, output_price, _cache_read, cache_write = pricing
        # Writing the prompt to the provider's cache can cost more than sending it.
        input_cost = input_tokens * input_price * max(1.0, cache_write)
        cost_usd = (input_cost + output_tokens * output_price) / 1_000_000
    return CallEstimate(input_tokens, output_tokens, cost_usd)


def judge_caps(
    caps: Sequence[Cap], find_reason: Callable[[Sequence[Cap]], str | None]
) -> Refusal | None:
    """Return why *caps* refuse to go on, or None.

    The caps that nobody can pass come first, so a person is never asked in vain.

    Args:
        caps: The session, turn, and daily caps.
        find_reason: Returns why some caps refuse, or None.
    """
    if reason := find_reason([cap for cap in caps if not cap.can_be_passed]):
        return Refusal(reason)
    reason = find_reason(caps)
    return Refusal(reason, can_be_passed=True) if reason else None


def reached_cap_reason(caps: Iterable[Cap]) -> str | None:
    """Return why no more calls may run, or ``None`` while every cap has room."""
    for cap in caps:
        if 0 < cap.limit <= cap.spent:
            return (
                f"{cap.period} {cap.unit} cap reached: {_amount(cap, cap.spent)} of "
                f"{_limit(cap)} used. Raise `{cap.setting}`, then start a new session."
            )
    return None


def crossed_cap_reason(caps: Iterable[Cap], estimate: CallEstimate) -> str | None:
    """Return why *estimate* doesn't fit under the caps, or ``None`` when it does.

    A cost cap can't judge a call whose model has no known price, so it is skipped.
    """
    for cap in caps:
        call: float | None = estimate.input_tokens + estimate.output_tokens
        if cap.unit == "cost":
            call = estimate.cost_usd
        if call is not None and cap.limit > 0 and cap.spent + call > cap.limit:
            fix = f"Raise `{cap.setting}`"
            if estimate.has_tokens:
                allowed = f"(this call allows {estimate.output_tokens:,})"
                fix += f" or lower `agent.max_tokens` {allowed}"
            return (
                f"{cap.period} {cap.unit} cap of {_limit(cap)}: {_amount(cap, cap.spent)} used, "
                f"and the next call could use up to {_amount(cap, call)}. {fix}, "
                "then start a new session."
            )
    return None


def _amount(cap: Cap, value: float) -> str:
    return f"${value:.4f}" if cap.unit == "cost" else f"{value:,.0f} tokens"


def _limit(cap: Cap) -> str:
    # A cap is a round number the user typed, so show it that way unless it has more digits.
    is_whole_cents = cap.unit == "cost" and round(cap.limit, 2) == cap.limit
    return f"${cap.limit:.2f}" if is_whole_cents else _amount(cap, cap.limit)


def unenforced_cap_warning(
    caps: Iterable[Cap], estimate: CallEstimate, model: str, base_url: str
) -> str | None:
    """Return a warning when a cost cap is set but *model* has no known price.

    A local model costs nothing, so its cost cap has nothing to enforce.
    """
    is_capped = any(cap.unit == "cost" and cap.limit > 0 for cap in caps)
    if not is_capped or estimate.cost_usd is not None or is_local_server(base_url):
        return None
    warning = (
        f"Hachi has no price for {model}, so it counts its cost as $0 and your cost cap "
        "can't stop it."
    )
    if not estimate.has_tokens:
        return warning
    return (
        f"{warning} Give the model a price under `routing.model_overrides`, or set "
        "`limits.max_session_tokens` or `limits.max_turn_tokens`."
    )


def is_local_server(base_url: str) -> bool:
    """Return whether a model server runs on this machine or network, or is Ollama."""
    try:
        address = urlsplit(base_url if "//" in base_url else f"//{base_url}")
        host, port = (address.hostname or "").lower(), address.port
    except ValueError:
        return False
    if port == _OLLAMA_PORT or host == "localhost" or host.endswith((".localhost", ".local")):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:  # a host name, not an address
        return False
    return not ip_is_public(host)
