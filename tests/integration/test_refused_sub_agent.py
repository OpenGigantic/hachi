"""A sub-agent that a spending cap stopped doesn't report success."""

from __future__ import annotations

import json
from collections.abc import Callable

from hachi.core.llm import ToolCall
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure
from tests.integration.test_background_spending import PRICED, _spend

Boot = Callable[[], AgentSession]


def test_a_refused_sub_agent_reports_an_error(
    decoy: ModelServer, chosen: ModelServer, boot: Boot
) -> None:
    configure(chosen, *PRICED, more="[limits]\nmax_daily_cost_usd = 1.0\n")
    _spend(1.0)
    registry = boot().loop.registry
    task = {"role": "researcher", "task": "Compare the two offers."}

    alone = str(registry.execute(ToolCall(id="t1", name="delegate_task", input=task)))
    many = ToolCall(id="t2", name="delegate_parallel_tasks", input={"tasks": [task, task]})
    parallel = json.loads(str(registry.execute(many)))

    assert chosen.requests == []
    assert "Status: error" in alone
    assert "limits.max_daily_cost_usd" in alone
    assert [result["status"] for result in parallel["results"]] == ["error", "error"]
    assert parallel["summary"].startswith("0/2")
