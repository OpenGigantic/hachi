"""Read the token budget for the active conversation from the environment."""

from __future__ import annotations

import logging

from hachi.core.config import read_env

logger = logging.getLogger(__name__)

_BUDGET_VAR = "HACHI_MAX_ACTIVE_TOKENS"


def token_budget_from_env(default: int) -> int:
    """Return the budget set in ``HACHI_MAX_ACTIVE_TOKENS``, or a default.

    A value that isn't a whole number above zero is named in a warning and not
    used, so a typing mistake doesn't stop the chat.

    Args:
        default: The budget to use when the variable isn't set or can't be used.

    Returns:
        The budget in estimated tokens.
    """
    raw = read_env(_BUDGET_VAR)
    if not raw:
        return default
    try:
        budget = int(raw)
    except ValueError:
        budget = 0
    if budget > 0:
        return budget
    logger.warning(
        "%s is %r, which isn't a whole number above zero. Using the default of %d tokens.",
        _BUDGET_VAR,
        raw,
        default,
    )
    return default
