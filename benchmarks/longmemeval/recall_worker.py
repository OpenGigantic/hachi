"""Ask one question of a booted Hachi session and save what memory gave the model.

The runner starts this module as its own process, with the environment pointing at a
throwaway copy of the question's Hachi home. The session is a real one from
``boot_agent``. Only its model client is replaced, by one that records the prompt, so
the benchmark measures whatever the turn puts there.

Usage:
    python -m benchmarks.longmemeval.recall_worker REQUEST.json REPLY.json
"""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from benchmarks.longmemeval.ingest import Home, require_home
from hachi.core.llm import BaseLLMClient, LLMResponse, Message
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import boot_agent
from hachi.jobs.queue import JobStatus, SQLiteJobQueue

if TYPE_CHECKING:
    from hachi.gateway.orchestrator import AgentSession

_RECALLED_HEADING = "--- RECALLED CONTEXT ---"
# How many items to ask for. Each size is its own search, because a search may rank
# differently when it's asked for more.
LIST_SIZES = (5, 10, 20)
_TIMED_SEARCHES = 5
_JOBS_TIMEOUT_SECONDS = 60.0


class RecallRequest(BaseModel):
    """What to ask, and where Hachi's folders are.

    Attributes:
        home: The copy of the home to boot on.
        question: The question.
        opening: A message about something else, sent first in the second session.
    """

    home: Path
    question: str
    opening: str


class RecallReply(BaseModel):
    """What Hachi's memory returned for a question.

    Attributes:
        first_turn: The memory text in the prompt when the question opens a session.
        later_turn: The memory text when the question follows a message on another topic.
        facts: For each list size, the ids of the facts found, best first.
        episodes: The same for session episodes.
        index_seconds: The first search, which loads the model and embeds the memory.
        search_seconds: The median time of a search after that.
    """

    first_turn: str
    later_turn: str
    facts: dict[int, list[str]]
    episodes: dict[int, list[str]]
    index_seconds: float
    search_seconds: float


class PromptRecorder(BaseLLMClient):
    """A model client that keeps the prompts it gets and says nothing useful."""

    model = "prompt-recorder"

    def __init__(self) -> None:
        """Create a recorder with no prompts."""
        self.prompts: list[tuple[str, str]] = []

    def generate(
        self,
        messages: list[Message],  # noqa: ARG002 (the interface's signature)
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,  # noqa: ARG002
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        """Record the system prompt and its per-turn part."""
        self.prompts.append((system_prompt or "", dynamic_system or ""))
        return LLMResponse(content="Yes.", stop_reason="end_turn")


def memory_text(prompt: tuple[str, str], base_prompt: str) -> str:
    """Return the part of a turn's system prompt that came from memory.

    Args:
        prompt: The cacheable part and the per-turn part of the system prompt.
        base_prompt: The session's system prompt without memory.

    Raises:
        RuntimeError: When the prompt no longer starts with the base prompt.
    """
    cacheable, dynamic = prompt
    if not cacheable.startswith(base_prompt):
        raise RuntimeError("the turn's prompt doesn't start with the session's base prompt")
    recalled = dynamic.partition(_RECALLED_HEADING)[2]
    return "\n\n".join(p for p in (cacheable[len(base_prompt) :].strip(), recalled.strip()) if p)


def recall(request: RecallRequest) -> RecallReply:
    """Boot a session per setting, ask the question, and collect what memory returned.

    Raises:
        RuntimeError: When Hachi's folders aren't the request's, or when the memory
            holds something and no turn shows any of it.
    """
    require_home(Home(request.home))
    session, recorder = _open_session()
    provider = session.memory_provider
    if provider is None:
        raise RuntimeError("the session has no memory provider")
    started = time.perf_counter()
    provider.search(request.question, 5)
    index_seconds = time.perf_counter() - started
    facts = {n: _ids(provider.search(request.question, n)) for n in LIST_SIZES}
    episodes = {n: _ids(provider.search_episodes(request.question, n)) for n in LIST_SIZES}
    timings = []
    for _ in range(_TIMED_SEARCHES):
        started = time.perf_counter()
        provider.search(request.question, 5)
        timings.append(time.perf_counter() - started)

    # Each session stays open: closing one writes its own episode into the memory.
    session.chat(request.question)
    first_turn = memory_text(recorder.prompts[-1], session.loop.base_system_prompt)
    _delete_messages(session)

    session, recorder = _open_session()
    session.chat(request.opening)
    _wait_for_prefetch()
    session.chat(request.question)
    later_turn = memory_text(recorder.prompts[-1], session.loop.base_system_prompt)

    if (facts[5] or episodes[5]) and not (first_turn and later_turn):
        raise RuntimeError("memory found something, but the prompt has none of it")
    return RecallReply(
        first_turn=first_turn,
        later_turn=later_turn,
        facts=facts,
        episodes=episodes,
        index_seconds=index_seconds,
        search_seconds=statistics.median(timings),
    )


def _ids(results: list[dict[str, Any]]) -> list[str]:
    return [str(result["id"]) for result in results]


def _open_session() -> tuple[AgentSession, PromptRecorder]:
    session = boot_agent()
    recorder = PromptRecorder()
    session.loop.llm_client = recorder
    return session, recorder


def _delete_messages(session: AgentSession) -> None:
    """Delete a session's messages, so a later session can't recall the question itself."""
    store = SessionStore()
    try:
        store.delete_session(session.snapshot_session_state().session_id)
    finally:
        store.shutdown()


def _wait_for_prefetch() -> None:
    """Wait until Hachi has done the search it queues for the next turn.

    A person takes longer to type than that search takes. Without the wait, the next
    turn would find no result and search again, which real turns rarely do.

    Raises:
        RuntimeError: When the search failed or took too long.
    """
    queue = SQLiteJobQueue(recover=False)
    deadline = time.monotonic() + _JOBS_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        jobs = queue.get_recent_jobs(job_type="prefetch")
        if jobs and all(job.status is JobStatus.COMPLETED for job in jobs):
            return
        time.sleep(0.05)
    raise RuntimeError("the search for the next turn didn't finish")


def main(argv: list[str]) -> int:
    """Read the request file, run it, and write the reply file."""
    request_path, reply_path = map(Path, argv)
    request = RecallRequest.model_validate_json(request_path.read_text(encoding="utf-8"))
    reply_path.write_text(recall(request).model_dump_json(), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
