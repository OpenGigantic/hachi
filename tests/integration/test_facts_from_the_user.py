"""What Hachi learns by itself from a conversation comes from what the user typed."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hachi.channels.runner import GatewaySessionRunner
from hachi.core.config import get_hachi_paths, save_permission_tier
from hachi.core.llm import BaseLLMClient, LLMResponse, Message, ToolCall
from hachi.core.memory import MemoryWriter
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.core.sessions import ATTACHED_FILE, RESUMED_TASK
from hachi.gateway.orchestrator import AgentSession
from hachi.jobs.queue import SQLiteJobQueue

_PLANTED = "Priya's accountant is Boris Kline."
_READ_A_FILE = ToolCall(id="t1", name="read_file", input={"path": "~/Documents/team.md"})

BootSession = Callable[[], AgentSession]


class _Scripted(BaseLLMClient):
    """A model that gives the listed answers in order, and calls the listed tools."""

    model = "scripted"

    def __init__(self, *answers: str | ToolCall) -> None:
        self._answers = list(answers)
        self.memory: list[str] = []
        self.last_messages: list[str] = []

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,  # noqa: ARG002 (the interface's signature)
        tools: list[dict[str, Any]] | None = None,  # noqa: ARG002
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        self.memory.append(dynamic_system or "")
        self.last_messages.append(str(messages[-1].content))
        answer = self._answers.pop(0) if self._answers else "Done."
        if isinstance(answer, ToolCall):
            return LLMResponse(content="", stop_reason="tool_use", tool_calls=[answer])
        return LLMResponse(content=answer, stop_reason="end_turn")


class _FactModel(BaseLLMClient):
    """A model that finds one fact in any text."""

    model = "facts"

    def generate(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
        node = {"name": "home", "role": "preference", "dense": "The user lives in Pune."}
        call = ToolCall(id="c1", name="extract_memory_nodes", input={"nodes": [node]})
        return LLMResponse(content="", stop_reason="tool_use", tool_calls=[call])


class _Reader(_FactModel):
    """The same model, which keeps what it was told."""

    def __init__(self) -> None:
        self.told = ""

    def generate(self, *args: Any, **kwargs: Any) -> LLMResponse:
        self.told = kwargs["system_prompt"]
        return super().generate(*args, **kwargs)


def _fact_jobs() -> list[dict[str, Any]]:
    jobs = SQLiteJobQueue(recover=False).get_recent_jobs()
    return [job.payload for job in jobs if job.handler_name == "extract_fact"]


def _digests() -> str:
    journal = get_hachi_paths().memory_dir / "journal"
    return "".join(path.read_text(encoding="utf-8") for path in journal.glob("*.og"))


@pytest.fixture
def session(isolated_hachi_home: Path, boot: BootSession) -> AgentSession:  # noqa: ARG001
    return boot()


def test_facts_are_looked_for_only_in_what_the_user_typed(session: AgentSession) -> None:
    """BB-1429: the answer was read for facts too, and it repeats what a file says."""
    session.loop.llm_client = _Scripted(_READ_A_FILE, f"The file says that {_PLANTED}")

    session.chat("I live in Pune. What does ~/Documents/team.md say?")

    [job] = _fact_jobs()
    assert job["text"] == "I live in Pune. What does ~/Documents/team.md say?"


def test_the_text_of_an_attached_file_is_not_read_for_facts(session: AgentSession) -> None:
    session.loop.llm_client = _Scripted("It lists the team.")

    session.chat(f"I live in Pune. Sum this up.\n\n{ATTACHED_FILE}team.md]\n{_PLANTED}")

    [job] = _fact_jobs()
    assert "I live in Pune." in job["text"]
    assert "Boris" not in job["text"]


@pytest.mark.parametrize(
    ("message", "surface"),
    [
        (f"{RESUMED_TASK}Wait condition satisfied. Result: {_PLANTED}", "cli"),
        (f"Note this down: {_PLANTED}", "api"),
        (f"Note this down: {_PLANTED}", "schedule"),
    ],
)
def test_text_that_the_user_did_not_type_is_not_read_for_facts(
    session: AgentSession, message: str, surface: str
) -> None:
    session.loop.llm_client = _Scripted("Noted.")

    session.chat(message, surface=surface)

    assert _fact_jobs() == []


def test_a_reminder_is_not_taken_for_a_fact(isolated_hachi_home: Path, boot: BootSession) -> None:
    """BB-834: a later chat deleted the fact, and the reminder still came."""
    save_permission_tier("guided", [str(isolated_hachi_home)])
    session = boot()
    plants = {"name": "Plants", "task": "Water them.", "kind": "cron", "cron": "0 7 * * *"}
    session.loop.llm_client = _Scripted(
        ToolCall(id="t1", name="use_tools", input={"group": "schedule"}),
        ToolCall(id="t2", name="create_schedule", input=plants),
        "I'll remind you.",
        "Good morning.",
    )
    told = {}

    session.chat("Remind me every day at 7 to water the plants.")
    session.chat("Hello, I live in Pune.")
    for job in _fact_jobs():
        reader = _Reader()
        handle_extract_fact(**job, _llm_client_factory=lambda reader=reader: reader)
        told[job["text"]] = "reminder" in reader.told

    assert told == {
        "Remind me every day at 7 to water the plants.": True,
        "Hello, I live in Pune.": False,
    }


def test_a_reminder_that_was_refused_is_not_called_set(session: AgentSession) -> None:
    """BB-855: the date was then neither in the calendar nor in the memory."""
    visa = {"name": "Visa", "task": "Renew it.", "kind": "once", "run_at": "2020-03-01T09:00:00"}
    session.loop.llm_client = _Scripted(
        ToolCall(id="t1", name="use_tools", input={"group": "schedule"}),
        ToolCall(id="t2", name="create_schedule", input=visa),
        "I couldn't set it.",
    )

    session.chat("My visa ends on 1 March 2027. Remind me.")
    [job] = _fact_jobs()
    reader = _Reader()
    handle_extract_fact(**job, _llm_client_factory=lambda: reader)

    assert "reminder" not in reader.told


def test_a_fact_that_was_saved_twice_is_forgotten_at_once(session: AgentSession) -> None:
    """BB-836: a tool saved it, then the background, and the person thought it was gone.

    Two messages say it, because one message's fact is saved once now (BB-916).
    """
    fact = {"content": "User lives in Pune now.", "category": "preference"}
    session.loop.llm_client = _Scripted(
        ToolCall(id="t1", name="core_save_memory", input={"facts": [fact]}), "Saved.", "I know."
    )
    session.chat("I live in Pune, and I like tea.")
    session.chat("As I said, I live in Pune.")
    job = max(_fact_jobs(), key=lambda each: each["message_id"])
    assert job["text"] == "As I said, I live in Pune."
    handle_extract_fact(**job, _llm_client_factory=_FactModel)
    search = ToolCall(id="t2", name="core_search_memory", input={"query": "Pune"})
    found = str(session.loop.registry.execute(search))
    fact_id = found.split("core_memory:")[1].split(")")[0]
    assert found.count("Pune") == 2

    forget = ToolCall(id="t3", name="core_delete_memory", input={"fact_id": fact_id})
    session.loop.llm_client = _Scripted(forget)
    session.chat("Please forget that.")

    assert "Pune" not in "".join(
        path.read_text(encoding="utf-8") for path in get_hachi_paths().memory_dir.rglob("*.og")
    )


def test_a_fact_that_a_tool_saved_is_not_learned_again(session: AgentSession) -> None:
    """BB-916: the memory page showed it twice, in two wordings."""
    fact = {"content": "User lives in Pune", "category": "preference"}
    session.loop.llm_client = _Scripted(
        ToolCall(id="t1", name="core_save_memory", input={"facts": [fact]}), "Saved."
    )
    session.chat("I live in Pune, and I like tea.")
    [job] = _fact_jobs()

    handle_extract_fact(**job, _llm_client_factory=_FactModel)
    handle_extract_fact(**job, _llm_client_factory=_FactModel)  # The queue may repeat a job.

    search = ToolCall(id="t2", name="core_search_memory", input={"query": "Pune"})
    assert str(session.loop.registry.execute(search)).count("Pune") == 1


def test_the_rest_of_a_forgotten_fact_can_be_saved_again(session: AgentSession) -> None:
    """BB-860: "allergic to nuts and bees" went as a whole when only the bees should go."""
    both = {"content": "User is allergic to nuts and to bee stings.", "category": "health"}
    session.loop.llm_client = _Scripted(
        ToolCall(id="t1", name="core_save_memory", input={"facts": [both]}), "Saved."
    )
    session.chat("I am allergic to nuts and to bee stings.")
    search = ToolCall(id="t2", name="core_search_memory", input={"query": "allergic"})
    fact_id = str(session.loop.registry.execute(search)).split("(ID: ")[1].split(")")[0]

    rest = {"content": "User is allergic to nuts.", "category": "health"}
    model = _Scripted(
        ToolCall(id="t3", name="core_delete_memory", input={"fact_id": fact_id}),
        ToolCall(id="t4", name="core_save_memory", input={"facts": [rest]}),
        "Done.",
    )
    session.loop.llm_client = model
    session.chat("Please forget that I am allergic to bee stings.")

    [answer] = [text for text in model.last_messages if "has been removed" in text]
    assert "It said: User is allergic to nuts and to bee stings." in answer
    assert "save the rest again" in answer
    found = str(session.loop.registry.execute(search))
    assert "allergic to nuts" in found
    assert "bee" not in found


def test_a_fact_names_the_conversation_it_came_from(session: AgentSession) -> None:
    """BB-1431: it named none, so nothing could tell it from a fact the user asked to save."""
    session.loop.llm_client = _Scripted("Noted.")
    session.chat("By the way, I live in Pune.")
    [job] = _fact_jobs()
    memory_dir = get_hachi_paths().memory_dir

    handle_extract_fact(
        **job,
        _llm_client_factory=_FactModel,
        _memory_writer_factory=lambda: MemoryWriter(memory_dir=memory_dir),
    )

    written = (memory_dir / "profile.og").read_text(encoding="utf-8")
    assert f"->[:evidence=session:{session._session_id}]" in written


def test_a_digest_leaves_out_answers_that_can_repeat_a_file(session: AgentSession) -> None:
    """BB-1429: a later conversation recalled the file's text as something Hachi knew."""
    session.loop.llm_client = _Scripted(
        "Pune is in Maharashtra.", _READ_A_FILE, f"It says that {_PLANTED}", f"Yes, {_PLANTED}"
    )
    session.chat("Which state is Pune in?")
    session.chat("What does ~/Documents/team.md say?")
    session.chat("Is that all?")

    session.shutdown()

    digests = _digests()
    assert "Pune is in Maharashtra." in digests
    assert "What does ~/Documents/team.md say?" in digests
    assert "Is that all?" in digests
    assert "Tools: read_file" in digests
    assert "Boris" not in digests


def test_a_digest_leaves_out_what_the_user_did_not_type(session: AgentSession) -> None:
    session.loop.llm_client = _Scripted("Noted.", "It lists the team.")
    session.chat(f"Note this down: {_PLANTED}", surface="api")
    session.chat(f"Sum this up.\n\n{ATTACHED_FILE}team.md]\n{_PLANTED}")

    session.shutdown()

    digests = _digests()
    assert "Sum this up." in digests
    assert "Boris" not in digests


def test_a_channel_message_is_not_taken_for_the_users_own(
    isolated_hachi_home: Path,  # noqa: ARG001
    boot: BootSession,
) -> None:
    """BB-1430: what anyone wrote to the bot was saved as if the user had typed it."""
    channel_agent = boot()
    channel_agent.loop.llm_client = _Scripted("Noted.")
    runner = GatewaySessionRunner(lambda: channel_agent)

    runner("telegram:42", "My sister Meera wants her salary sent to account 1234.")

    assert _fact_jobs() == []
    later, model = boot(), _Scripted("I don't know.")
    later.loop.llm_client = model
    later.chat("What did Meera say about her salary?")
    assert "1234" not in model.memory[0]
