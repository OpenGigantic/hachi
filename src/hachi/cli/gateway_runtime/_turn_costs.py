"""What each turn of a session used, from the totals that its events carry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.events import (
    SESSION_CHAT_COMPLETED,
    SESSION_CHAT_FAILED,
    SESSION_CHAT_STARTED,
    USAGE_UPDATED,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.core.events import RuntimeEventSnapshot

_WITHIN_A_TURN = (USAGE_UPDATED, SESSION_CHAT_COMPLETED, SESSION_CHAT_FAILED)


@dataclass(slots=True)
class TurnCost:
    """What one turn used.

    Attributes:
        tokens: Its tokens, input and output together.
        cost_usd: Its cost.
    """

    tokens: int = 0
    cost_usd: float = 0.0


def read_turn_costs(events: Iterable[RuntimeEventSnapshot]) -> list[TurnCost]:
    """Return what each turn used, from the first turn to the last, without the free ones.

    Each event holds the total of the whole session. The start of a turn sets where its own
    part begins, because a title, or the time before a restart, can have cost something
    since the last turn (BB-678).

    Args:
        events: The session's events, in order. They can begin in the middle of a turn.
    """
    turns: dict[str | None, TurnCost] = {}
    before: tuple[int, float] | None = None
    for event in events:
        cost_usd = event.payload.get("estimated_cost_usd")
        if cost_usd is None or event.name not in (SESSION_CHAT_STARTED, *_WITHIN_A_TURN):
            continue
        total = (int(event.payload.get("total_tokens") or 0), float(cost_usd))
        if before is not None and event.name in _WITHIN_A_TURN:
            turn = turns.setdefault(event.turn_id, TurnCost())
            turn.tokens += max(0, total[0] - before[0])
            turn.cost_usd += max(0.0, total[1] - before[1])
        before = total
    return [turn for turn in turns.values() if turn.tokens or turn.cost_usd]
