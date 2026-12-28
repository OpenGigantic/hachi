"""What the main agent gets back from the tasks that it delegates (BB-423, BB-424)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from hachi.core.agent import (
    DelegationTerms,
    ExecutionLoop,
    SubAgentMemory,
    ToolRegistry,
    delegate_on,
)
from hachi.core.llm import (
    CostTracker,
    LLMResponse,
    OpenAICompatibleClient,
    TokenUsage,
    ToolCall,
)
from hachi.core.memory import Delegation
from hachi.core.obs.trace import TraceContext, bind
from hachi.tools.delegation_tools import register_delegation_tools
from tests.integration.model_server import ModelServer


@dataclass(frozen=True)
class _LongReply:
    """A reply that starts with *text*, and goes on for some *seconds*."""

    text: str
    seconds: float

    def stream(self) -> Iterator[str]:
        yield self.text
        ends_at = time.monotonic() + self.seconds
        while time.monotonic() < ends_at:
            time.sleep(0.1)
            yield " And more."


Step = Callable[[], str | ToolCall | _LongReply]


class _Model:
    """Answers each conversation with the steps written for the task it starts with."""

    model = "fake"

    def __init__(self, **steps: list[Step]) -> None:
        self._steps = steps
        self.asked: list[str] = []

    def generate_stream(self, messages: list[Any], **_: object) -> Iterator[str]:
        task = str(messages[0].content)
        self.asked.append(task)
        step = self._steps[task][sum(message.role == "assistant" for message in messages)]
        reply = step()
        if isinstance(reply, ToolCall):
            return LLMResponse(tool_calls=[reply], usage=TokenUsage())
        if isinstance(reply, _LongReply):
            yield from reply.stream()
            reply = reply.text
        else:
            yield reply
        return LLMResponse(content=reply, usage=TokenUsage())


class _Memory:
    """Keeps what the delegation tools log."""

    def __init__(self) -> None:
        self.logged: list[Delegation] = []
        self.facts: list[str] = []

    def log_delegation(self, delegation: Delegation) -> str:
        self.logged.append(delegation)
        return "d1"

    def upsert(self, text: str, category: str) -> str:
        self.facts.append(text)
        return "f1"

    def add_fact_source(self, fact_id: str, source: object) -> None: ...


def _says(text: str, after: float = 0.0) -> Step:
    def _step() -> str:
        time.sleep(after)
        return text

    return _step


def _uses(tool: str, after: float = 0.0) -> Step:
    def _step() -> ToolCall:
        time.sleep(after)
        return ToolCall(id="s1", name=tool, input={})

    return _step


class _Chat:
    """A main agent that makes one delegation call and then answers."""

    def __init__(self, sub_agents: _Model, **limits: float) -> None:
        self.memory = _Memory()
        self.written: list[float] = []
        registry = ToolRegistry()
        registry.register(
            {
                "name": "write_file",
                "description": "Write.",
                "input_schema": {"type": "object", "properties": {}},
            },
            lambda: self.written.append(time.monotonic()) or "written",
        )
        register_delegation_tools(
            registry,
            memory=self.memory,  # type: ignore[arg-type]
            sub_agent_llm=sub_agents,
            cost_tracker=CostTracker(),
        )
        self.registry = registry
        self._limits = limits
        self.reply = ""
        self.loop: ExecutionLoop | None = None

    def call(self, tool: str, **arguments: object) -> dict[str, Any]:
        """Run a turn in which the model calls *tool*, and return the tool's result."""
        delegate = ToolCall(id="t1", name=tool, input=dict(arguments))
        main = _Model(go=[lambda: delegate, _says("All done.")])
        memory = SubAgentMemory()
        wall = self._limits.get("turn", 60.0)
        self.loop = ExecutionLoop(main, self.registry, memory, max_wall_seconds=wall)
        self.loop.per_tool_timeout_seconds = self._limits.get("tool", 120.0)
        self.loop.add_user_message("go")
        try:
            self.reply = self.loop.run(max_iterations=4)
        finally:
            self.loop.shutdown(wait=False)
        blocks = [m.content for m in memory.history if m.role == "user"][1]
        return dict(blocks[0])  # type: ignore[arg-type]

    def in_parallel(self, *tasks: str, timeout_sec: float = 30) -> list[dict[str, Any]]:
        """Delegate *tasks* in one call, and return the result of each."""
        self.answer = self._parallel(tasks, timeout_sec)
        return list(self.answer["results"])

    def _parallel(self, tasks: tuple[str, ...], timeout_sec: float) -> dict[str, Any]:
        specs = [{"role": "coder", "task": task} for task in tasks]
        result = self.call("delegate_parallel_tasks", tasks=specs, timeout_sec=timeout_sec)
        answer: dict[str, Any] = json.loads(result["content"])
        return answer


def _report(length: int) -> str:
    """Return a text of *length* characters in which every line is different."""
    return "\n".join(f"Finding {number}: ok." for number in range(length // 10))[:length]


def test_a_long_answer_of_a_sub_agent_arrives_whole() -> None:
    """BB-423: only the first 1,000 characters arrived, and nothing said so."""
    answer = _report(5_000)
    chat = _Chat(_Model(research=[_says(answer)]))

    result = chat.call("delegate_task", role="coder", task="research")

    assert answer in result["content"]


def test_a_cut_answer_says_how_much_is_missing() -> None:
    answer = _report(20_000)
    chat = _Chat(_Model(research=[_says(answer)]))

    text = chat.call("delegate_task", role="coder", task="research")["content"]

    assert answer[:6_000] in text
    assert answer[:6_001] not in text
    assert "14,000 of 20,000 characters are missing" in text
    assert "[Execution: " in text


def test_long_answers_share_the_room_of_one_result() -> None:
    """The loop cut the JSON of several long answers in the middle, so the last were lost."""
    chat = _Chat(_Model(a=[_says(_report(5_000))], b=[_says("Short.")], c=[_says(_report(9_000))]))

    first, second, third = chat.in_parallel("a", "b", "c")

    assert "Result: Short.\n[Execution: " in second["output"]
    assert "characters are missing" in first["output"]
    assert "characters are missing" in third["output"]
    assert min(len(first["output"]), len(third["output"])) > 3_000


def test_a_sub_agent_that_says_nothing_has_failed() -> None:
    """BB-423: an empty answer was reported as a success."""
    chat = _Chat(_Model(research=[_says("")]))

    text = chat.call("delegate_task", role="coder", task="research")["content"]

    assert "Status: error" in text
    assert "without an answer" in text
    assert [entry.status for entry in chat.memory.logged] == ["error"]


def test_a_task_for_an_unknown_role_has_failed() -> None:
    """BB-423: among parallel tasks, one that never started counted as done."""
    chat = _Chat(_Model())
    specs = [{"role": "wizard", "task": "x"}]

    result = json.loads(chat.call("delegate_parallel_tasks", tasks=specs)["content"])

    assert result["results"][0]["status"] == "error"
    assert result["summary"].startswith("0/1")


def test_a_single_task_may_take_longer_than_other_tools() -> None:
    """BB-541: the limit for every tool ended it, although its work was almost done."""
    chat = _Chat(_Model(research=[_says("The result.", after=1)]), tool=0.3)

    result = chat.call("delegate_task", role="coder", task="research")

    assert "The result." in result["content"]
    assert "Status: success" in result["content"]


def test_what_a_sub_agent_found_before_its_time_was_up_arrives() -> None:
    """BB-541: the main agent read only that the time was up."""
    long = _LongReply("The first file is written.", seconds=10)
    chat = _Chat(_Model(research=[_uses("write_file"), lambda: long]), turn=3)

    result = chat.call("delegate_task", role="coder", task="research")

    assert "The first file is written." in result["content"]
    assert "Status: timeout" in result["content"]
    assert [entry.status for entry in chat.memory.logged] == ["timeout"]
    assert chat.reply == "All done."


def test_a_finished_result_survives_a_slow_task() -> None:
    """BB-424: the limit for every tool ended the call first, and all results were lost."""
    model = _Model(quick=[_says("Quick result.")], slow=[_says("Late.", after=3)])
    chat = _Chat(model, tool=0.3)

    quick, slow = chat.in_parallel("quick", "slow", timeout_sec=1)

    assert (quick["status"], slow["status"]) == ("ok", "timeout")
    assert "Quick result." in quick["output"]
    assert "didn't finish within 1 second" in slow["output"]
    assert chat.reply == "All done."


def test_a_task_that_is_given_up_does_nothing_more() -> None:
    """BB-424: it kept running, and wrote its file after the main agent had gone on."""
    model = _Model(slow=[_uses("write_file", after=2), _says("Written.")])
    chat = _Chat(model)

    [slow] = chat.in_parallel("slow", timeout_sec=1)
    assert slow["status"] == "timeout"
    _wait_for(lambda: bool(chat.memory.logged))

    assert chat.written == []
    assert model.asked == ["slow"]
    [entry] = chat.memory.logged
    assert (entry.status, entry.summary) == ("timeout", "Sub-agent timed out after 2 seconds.")


def test_each_task_gets_the_whole_time_limit() -> None:
    """BB-424: tasks that waited for a free place lost that time from their own limit."""
    tasks = ("a", "b", "c", "d")
    model = _Model(**{task: [_says(f"Result {task}.", after=1.2)] for task in tasks})

    results = _Chat(model).in_parallel(*tasks, timeout_sec=2)

    assert [result["status"] for result in results] == ["ok"] * 4


def test_results_come_back_before_the_turn_runs_out_of_time() -> None:
    tasks = {"quick": [_says("Quick result.")]}
    tasks |= {task: [_says("Late.", after=7)] for task in ("a", "b", "c")}
    chat = _Chat(_Model(**tasks, waiting=[_says("Never.")]), turn=5)

    results = chat.in_parallel("quick", "a", "b", "c", "waiting", timeout_sec=300)

    assert [result["status"] for result in results] == ["ok"] + ["timeout"] * 4
    assert "didn't finish within" in results[1]["output"]
    assert "was not started" in results[4]["output"]
    assert chat.reply == "All done."


def test_the_result_names_the_tasks_beyond_the_tenth() -> None:
    model = _Model(**{f"t{number}": [_says("Done.")] for number in range(12)})
    chat = _Chat(model)

    results = chat.in_parallel(*(f"t{number}" for number in range(12)))

    assert len(results) == 10
    assert chat.answer["summary"].startswith("10/10")
    assert "Not started: the last 2," in chat.answer["summary"]


def test_a_stop_reaches_parallel_sub_agents() -> None:
    """BB-424: they kept working for a turn that a person had stopped."""
    working = threading.Event()
    model = _Model(
        slow=[lambda: working.set() or _uses("write_file", after=1)(), _says("Written.")]
    )
    chat = _Chat(model)

    def _stop() -> None:
        working.wait(10)
        assert chat.loop is not None
        chat.loop.cancel()

    stopper = threading.Thread(target=_stop)
    stopper.start()
    chat.call("delegate_parallel_tasks", tasks=[{"role": "coder", "task": "slow"}])
    stopper.join()
    _wait_for(lambda: bool(chat.memory.logged))

    assert chat.written == []


def test_a_sub_agent_does_nothing_after_its_time_is_up() -> None:
    """BB-546: the main agent read "timed out", and then the sub-agent wrote a file."""
    asked = threading.Event()

    def _ask_late() -> ToolCall:
        time.sleep(3.5)
        asked.set()
        return ToolCall(id="s1", name="write_file", input={})

    chat = _Chat(_Model(research=[_ask_late, _says("Written.")]), turn=3)

    chat.call("delegate_task", role="coder", task="research")
    asked.wait(10)
    _wait_for(lambda: bool(chat.memory.logged))

    assert chat.written == []
    assert [entry.status for entry in chat.memory.logged] == ["timeout"]


def test_a_task_without_any_time_left_is_not_started() -> None:
    """BB-546: no time left counted as no limit."""
    model = _Model(research=[_says("Found it.")])
    chat = _Chat(model)

    with delegate_on(DelegationTerms(seconds=0)):
        task = {"role": "coder", "task": "research"}
        report = chat.registry.execute(ToolCall(id="t1", name="delegate_task", input=task))

    assert "Found it." not in str(report)
    assert model.asked == []


def test_a_silent_model_does_not_hold_what_a_sub_agent_found(chosen: ModelServer) -> None:
    """BB-546: only a new piece of the answer made the sub-agent look at the clock."""
    chosen.answer = "The first file is written."
    chosen.during_answer = lambda: time.sleep(8)
    chat = _Chat(OpenAICompatibleClient(base_url=f"{chosen.url}/v1", model="m"), turn=3)
    started = time.monotonic()

    result = chat.call("delegate_task", role="coder", task="research")

    assert time.monotonic() - started < 4
    assert "The first file is written." in result["content"]


def test_a_parallel_task_is_logged_for_its_conversation() -> None:
    """BB-424: without the conversation's id, deleting it left the task in the log."""
    chat = _Chat(_Model(a=[_says("Done.")]))

    with bind(TraceContext("t", "chat-1", "p", "web")):
        chat.in_parallel("a")

    assert [entry.session_id for entry in chat.memory.logged] == ["chat-1"]


def _wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("It didn't happen within 20 seconds")
        time.sleep(0.02)
