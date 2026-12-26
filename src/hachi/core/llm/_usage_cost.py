"""What one model call costs, from its token counts and its model's prices."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.llm._client import TokenUsage


def prompt_tokens(usage: TokenUsage) -> int:
    """Return the size of a call's prompt, with the part that came from the cache."""
    return usage.input_tokens + usage.cache_read_tokens + usage.cache_creation_tokens


def usage_cost(usage: TokenUsage, pricing: tuple[float, float, float, float] | None) -> float:
    """Return the USD cost of one call, or 0.0 when its model has no known price.

    The input counters don't overlap: ``input_tokens`` is what the cache didn't hold, so
    each counter is priced at its own rate. The cache multipliers are per-model, because
    providers differ (Anthropic reads at about 0.1x, OpenAI at about 0.5x).
    """
    if pricing is None:
        return 0.0
    in_price, out_price, cache_read_mult, cache_write_mult = pricing
    return (
        usage.input_tokens * in_price
        + usage.cache_read_tokens * in_price * cache_read_mult
        + usage.cache_creation_tokens * in_price * cache_write_mult
        + usage.output_tokens * out_price
    ) / 1_000_000


def read_rates(
    price: object, prompt_tokens: int, cache_multipliers: tuple[float, float]
) -> tuple[float, float, float, float]:
    """Return the (input, output, cache_read_mult, cache_write_mult) of a model's price.

    Args:
        price: The model's price. Fields that it lacks count as 0, or as the defaults below.
        prompt_tokens: The size of the prompt. A model can cost more for a large one (BB-1367).
        cache_multipliers: The read and write multipliers of a price without its own.
    """
    threshold = getattr(price, "long_prompt_tokens", None)
    is_long = threshold is not None and prompt_tokens > threshold
    scale = float(getattr(price, "long_prompt_mult", 1.0)) if is_long else 1.0
    return (
        float(getattr(price, "input_per_mtok", 0.0)) * scale,
        float(getattr(price, "output_per_mtok", 0.0)) * scale,
        float(getattr(price, "cache_read_mult", cache_multipliers[0])),
        float(getattr(price, "cache_write_mult", cache_multipliers[1])),
    )
