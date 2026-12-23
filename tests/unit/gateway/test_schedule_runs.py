"""How a scheduled run ended, read from the results of its tools."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hachi.core.events import ToolCallSnapshot
from hachi.core.security import guard_untrusted
from hachi.gateway.schedule_runs import read_result
from hachi.jobs.scheduler import RunOutcome

_REASON = "It sends data out (`network_egress`)."


def _agent(result: str) -> SimpleNamespace:
    """Return an agent whose only tool call returned *result*."""
    call = ToolCallSnapshot("a_tool", "completed", result, 0.1, "2026-03-02T09:00:00+00:00")
    spent = SimpleNamespace(estimated_cost_usd=0.5)
    return SimpleNamespace(
        _session_id="conversation",
        loop=SimpleNamespace(cost_tracker=SimpleNamespace(snapshot=lambda: spent)),
        snapshot_tool_calls=lambda limit: (call,),
    )


@pytest.mark.parametrize(
    "result",
    [
        f"Permission Denied: {_REASON}",
        f"\u26d4 Permission Denied: {_REASON}",
        f"Action not approved: {_REASON}",
        f"\u26d4 Action not approved: {_REASON}",
        guard_untrusted(f"\u26d4 Action not approved: {_REASON}", source="google_reply_thread")[0],
    ],
)
def test_a_refused_tool_makes_the_run_refused(result: str) -> None:
    """BB-410: a reply to an email thread is labeled as untrusted, also when it is refused."""
    run = read_result(_agent(result), "I could not do it.")  # type: ignore[arg-type]

    assert (run.outcome, run.detail) == (RunOutcome.REFUSED, f"a_tool: {_REASON}")


@pytest.mark.parametrize(
    "result",
    [
        "rm: x: Permission denied",
        "The log says: Permission Denied: no key",
        guard_untrusted("Permission Denied: a page that starts like this", source="a page")[0],
    ],
)
def test_a_text_about_a_refusal_is_not_one(result: str) -> None:
    run = read_result(_agent(result), "Done.")  # type: ignore[arg-type]

    assert run.outcome is RunOutcome.COMPLETED


def test_only_the_tools_of_this_turn_count() -> None:
    agent = _agent(f"Permission Denied: {_REASON}")

    run = read_result(agent, "Done.", started_at="2026-03-02T10:00:00+00:00")  # type: ignore[arg-type]

    assert run.outcome is RunOutcome.COMPLETED
