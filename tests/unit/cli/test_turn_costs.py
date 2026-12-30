"""What each turn used, read from the running totals in the session's events (BB-678)."""

from __future__ import annotations

from hachi.cli.gateway_runtime._turn_costs import TurnCost, read_turn_costs
from hachi.core.events import (
    SESSION_CHAT_COMPLETED,
    SESSION_CHAT_FAILED,
    SESSION_CHAT_STARTED,
    USAGE_UPDATED,
    RuntimeEventSnapshot,
)


def _event(name: str, turn_id: str, tokens: int | None) -> RuntimeEventSnapshot:
    """An event of a session whose tokens cost a dollar each."""
    cost_usd = None if tokens is None else float(tokens)
    payload = {"total_tokens": tokens, "estimated_cost_usd": cost_usd}
    return RuntimeEventSnapshot(name, payload, "2026-12-24T12:00:00+00:00", turn_id=turn_id)


def _costs(*events: RuntimeEventSnapshot) -> list[TurnCost]:
    return read_turn_costs(events)


def test_the_calls_of_a_turn_are_one_row() -> None:
    assert _costs(
        _event(SESSION_CHAT_STARTED, "a", 0),
        _event(USAGE_UPDATED, "a", 2),
        _event(USAGE_UPDATED, "a", 5),
        _event(SESSION_CHAT_COMPLETED, "a", 5),
    ) == [TurnCost(5, 5.0)]


def test_a_call_without_a_whole_answer_stays_in_its_turn() -> None:
    assert _costs(
        _event(SESSION_CHAT_STARTED, "stopped", 0),
        _event(SESSION_CHAT_COMPLETED, "stopped", 3),
        _event(SESSION_CHAT_STARTED, "failed", 3),
        _event(SESSION_CHAT_FAILED, "failed", 7),
        _event(SESSION_CHAT_STARTED, "whole", 7),
        _event(USAGE_UPDATED, "whole", 8),
    ) == [TurnCost(3, 3.0), TurnCost(4, 4.0), TurnCost(1, 1.0)]


def test_what_came_before_a_turn_is_in_no_row() -> None:
    assert _costs(
        _event(SESSION_CHAT_STARTED, "after a restart", 100),
        _event(USAGE_UPDATED, "after a restart", 102),
        _event(SESSION_CHAT_STARTED, "after a title", 110),
        _event(USAGE_UPDATED, "after a title", 113),
    ) == [TurnCost(2, 2.0), TurnCost(3, 3.0)]


def test_events_that_begin_in_the_middle_of_a_turn_show_only_what_is_known() -> None:
    assert _costs(
        _event(USAGE_UPDATED, "old", 100),
        _event(USAGE_UPDATED, "old", 104),
    ) == [TurnCost(4, 4.0)]


def test_a_free_turn_and_an_event_without_totals_make_no_row() -> None:
    assert (
        _costs(
            _event(SESSION_CHAT_STARTED, "a", 5),
            _event(SESSION_CHAT_COMPLETED, "a", 5),
            _event(SESSION_CHAT_STARTED, "b", None),
            _event(SESSION_CHAT_COMPLETED, "b", None),
        )
        == []
    )
