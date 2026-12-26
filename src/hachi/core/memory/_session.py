"""The session memory manager.

This module manages conversation history for Hachi.
It keeps the context window from bloating during multi-task sessions through
automatic compaction, skill-switch detection, and a sliding window.

Architecture:
    - TaskLedger: A lightweight running log of completed tasks (never flushed).
    - Sliding Window: Only the most recent N raw messages are kept in active memory.
    - Skill-Switch Compaction: When the agent switches from one .og skill to another,
      all messages from the previous skill execution are compressed into a single summary.
    - Auto-Sync: After every completed turn, a background job looks for lasting facts in
      what the user typed. The user never needs to say "remember this."
    - Background work uses the durable job queue, not fire-and-forget daemon threads.
    - Persistence Interface: Designed so storage backends (SQLite, JSON, etc.)
      can be plugged in later without changing the public API.

Performance:
    - _sliding_window_compact() makes no SYNCHRONOUS LLM call inside
      prepare_for_turn(). prepare_for_turn() inserts a lightweight placeholder
      checkpoint immediately and enqueues a background job on the durable queue
      that generates the structured summary.
    - Summaries reuse the session's model client instead of opening a connection
      for each one.
"""

from __future__ import annotations

import logging
import threading
from functools import partial
from typing import TYPE_CHECKING, Any, Unpack

import httpx

from hachi.core.config import read_env
from hachi.core.llm import Message
from hachi.core.memory import _checkpoint, _history_window
from hachi.core.memory._fact_jobs import queue_fact_job
from hachi.core.memory._fact_sources import FactSource
from hachi.core.memory._open_questions import (
    note_before,
    place_checkpoint,
    take_open_question,
)
from hachi.core.memory._rewind import HistoryRewindMixin
from hachi.core.obs.trace import current as current_trace

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from hachi.core.llm import BaseLLMClient, ToolCall
    from hachi.core.memory._conversation import IterationState
    from hachi.core.memory._fact_prompt import MessageDetails

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# M1: episode summary builder (pure, deterministic, no LLM)
# ---------------------------------------------------------------------------


def build_episode_summary(interactions: list[dict[str, Any]], *, max_chars: int = 1500) -> str:
    """Build a rich, deterministic episode summary from interaction_log rows.

    Produces a plain-text digest the memory provider saves as the session's episode.
    NO LLM call is made: the output is deterministic and
    zero-cost so it can always run at session close.

    The summary format is:
        Episode: <N> turns
        - User: <truncated user_input>
          Agent: <truncated agent_output head>
          Tools: <comma-joined tool names, if any>

    Args:
        interactions: Rows from ``SessionStore.get_interactions()``. Each row is
                      a dict with at least ``user_input``, ``agent_output``, and
                      ``tool_calls`` (list[str]) keys.  Must be ordered
                      oldest-first (caller reverses the newest-first DB order
                      before passing here, or passes a raw slice; we treat the
                      list order as the turn order).
        max_chars:    Hard length cap; the summary is truncated with an ellipsis
                      note if it exceeds this limit.

    Returns:
        A plain-text summary string, or ``""`` for an empty interaction list.
    """
    if not interactions:
        return ""

    lines: list[str] = [f"Episode: {len(interactions)} turn(s)"]
    for row in interactions:
        user_in = (row.get("user_input") or "").strip()
        agent_out = (row.get("agent_output") or "").strip()
        tool_calls: list[str] = row.get("tool_calls") or []

        # Truncate individual fields so one verbose turn cannot dominate.
        user_snippet = user_in[:120] + ("…" if len(user_in) > 120 else "")
        agent_snippet = agent_out[:120] + ("…" if len(agent_out) > 120 else "")

        turn_line = f"- User: {user_snippet}\n  Agent: {agent_snippet}"
        if tool_calls:
            tools_str = ", ".join(str(t) for t in tool_calls[:10])
            turn_line += f"\n  Tools: {tools_str}"
        lines.append(turn_line)

    summary = "\n".join(lines)

    if len(summary) > max_chars:
        summary = summary[:max_chars] + "\n[… truncated]"

    return summary


# ---------------------------------------------------------------------------
# Write-quality gate helpers for auto-sync fact extraction.
#
# Trivial acknowledgements and extremely short strings carry no persistent
# value and should not be written to memory.  The filter is intentionally
# permissive: it drops only facts that are clearly too short (< 12 chars) or
# that match a small set of obvious one-word/two-word acknowledgements.
#
# The existing 30-char *combined* exchange gate in sync_turn already prevents
# most trivial turns from reaching LLM extraction; this filter provides a
# second line of defense against whatever short strings LLM extraction
# occasionally emits despite the "do not extract transient status" instruction.
# ---------------------------------------------------------------------------
# In UTF-8 bytes, because one Chinese or Hindi character says more than a letter (BB-396).
_MIN_FACT_LENGTH: int = 12

_TRIVIAL_FACT_PATTERNS: frozenset[str] = frozenset(
    {
        "ok",
        "okay",
        "yes",
        "no",
        "sure",
        "got it",
        "thanks",
        "thank you",
        "understood",
        "noted",
        "alright",
        "done",
        "great",
        "good",
        "nice",
        "cool",
        "agreed",
    }
)


def _is_substantive_fact(fact: str) -> bool:
    """Return True when ``fact`` is worth persisting to long-term memory.

    Rejects facts that are:
    - Shorter than ``_MIN_FACT_LENGTH`` bytes (after stripping whitespace).
    - A single-/two-word acknowledgement in ``_TRIVIAL_FACT_PATTERNS``.

    This guard is intentionally conservative. It only rejects clearly
    trivial content.  The existing 30-char combined-exchange gate in
    ``sync_turn`` already filters most short turns before LLM extraction runs.

    Args:
        fact: Candidate string extracted by the fact extraction LLM.

    Returns:
        True if the fact should be persisted, False if it should be skipped.
    """
    stripped = fact.strip()
    if len(stripped.encode()) < _MIN_FACT_LENGTH:
        return False
    if stripped.lower() in _TRIVIAL_FACT_PATTERNS:
        return False
    return True


def _record_extraction_spend(llm_client: Any, response: Any) -> None:
    """Record a fact-extraction LLM call's spend in the durable daily ledger.

    Background extraction then counts toward /spend and the daily cap (BB-31).
    A client that counts its calls has done it already (BB-569).
    """
    if getattr(llm_client, "counts_spending", False) is True:
        return
    try:
        from hachi.core.llm import record_background_usage

        usage = getattr(response, "usage", None)
        if usage is not None:
            record_background_usage(
                getattr(llm_client, "model", "unknown"), usage, feature="extraction"
            )
    except Exception:
        logger.debug("extract_facts: failed to record extraction spend", exc_info=True)


def _call_tool(
    llm_client: BaseLLMClient, text: str, instructions: str, tool: dict[str, Any]
) -> ToolCall | None:
    """Send a text to the model, and return its call of the only tool, if it made one."""
    response = llm_client.generate(
        messages=[Message(role="user", content=text)],
        system_prompt=instructions,
        tools=[tool],
    )
    _record_extraction_spend(llm_client, response)
    return next((c for c in response.tool_calls or [] if c.name == tool["name"]), None)


def _reason_to_skip(text: str, llm_client: object, memory_writer: object) -> str | None:
    """Return why no facts can come from *text*, as a job output, or None."""
    from hachi.core.llm import UnconfiguredLLMClient

    if llm_client is None or isinstance(llm_client, UnconfiguredLLMClient):
        return "skipped:no_api_key"
    if not text or len(text.strip().encode()) < 10:
        return "skipped:too_short"
    return "skipped:no_writer" if memory_writer is None else None


def extract_facts(
    text: str,
    *,
    llm_client: Any,
    memory_writer: Any = None,
    **details: Unpack[MessageDetails],
) -> str:
    """Extract lasting facts from what the user typed and write them to the memory files.

    ``handle_extract_fact`` in ``job_handlers.py`` calls it from a durable job, which
    rebuilds its services from config so the job survives a process restart.

    Uses a schema-constrained tool call that returns typed nodes, which the
    ``memory_writer`` writes to the ``.og`` memory files through the memory guard.

    Args:
        text:          What the user typed. Only the first 3,000 characters are read.
        llm_client:    A BaseLLMClient with a ``.generate()`` method.
        memory_writer: The MemoryWriter for the memory files; without one, nothing is
                       extracted.
        details:       What is known about the message.

    Returns:
        A short status string suitable for use as a job output, e.g.
        ``"extracted_typed:2"`` or ``"skipped:no_writer"``.
    """
    if skipped := _reason_to_skip(text, llm_client, memory_writer):
        return skipped
    snippet = text[:3000]

    # ---- M1 typed path ----
    from hachi.core.memory._fact_prompt import (
        FACT_INSTRUCTIONS,
        FACT_TOOL,
        REMINDER_INSTRUCTIONS,
        describe_message,
        read_list,
        read_nodes,
    )
    from hachi.core.memory._known_facts import leave_out_known
    from hachi.core.memory._tool_support import refuses_tools, report_no_tool_call
    from hachi.core.memory._writer import MemoryNode, _slugify

    model = str(getattr(llm_client, "model", "unknown"))
    session_id = details.get("session_id", "")
    message = describe_message(snippet, details.get("said_on", ""))
    more = REMINDER_INSTRUCTIONS if details.get("has_reminder") else ""
    try:
        call = _call_tool(llm_client, message, FACT_INSTRUCTIONS + more, FACT_TOOL)
    except httpx.HTTPStatusError as exc:
        if refuses_tools(exc):
            return report_no_tool_call(model)
        raise
    if call is None:
        return report_no_tool_call(model)

    raw_nodes = read_nodes(call.input)
    if not raw_nodes:
        logger.debug("extract_facts (typed): no nodes extracted")
        return "extracted_typed:0"

    nodes: list[MemoryNode] = []
    for raw in raw_nodes:
        dense = str(raw.get("dense", ""))[:200]
        if not _is_substantive_fact(dense):  # BB-159
            continue
        role = raw.get("role", "fact")
        if role not in ("fact", "preference", "event", "rule", "task", "person"):
            role = "fact"
        name = _slugify(str(raw.get("name") or dense[:40]))
        project, person = str(raw.get("project_slug") or ""), str(raw.get("person") or "")
        nodes.append(
            MemoryNode(
                name=name,
                role=role,
                dense=dense,
                keywords=read_list(raw.get("keywords")),
                session_id=session_id,
                project_slug=_slugify(project) if project else "",
                person_slug=_slugify(person) if person else "",
                always=raw.get("always") is True,
                status=str(raw.get("status") or ""),
                edges=read_list(raw.get("edges")),
            )
        )

    known, ask = details.get("known", {}), partial(_call_tool, llm_client)
    nodes = leave_out_known(nodes, known, memory_writer, ask)

    written = memory_writer.write_nodes(nodes, session_id=session_id)
    logger.debug("extract_facts (typed): wrote %d nodes", written)

    return f"extracted_typed:{written}"


# Estimated-token threshold above which prepare_for_turn() losslessly clears large,
# re-fetchable tool outputs from older turns. Set high so ordinary short conversations
# are never touched, only large contexts. Exposed at module level so tests
# can monkeypatch it.
_TOOL_RESULT_CLEAR_TOKENS = 12000

# Placeholder swapped in for large, re-fetchable tool outputs in older turns. The
# wording tells the model the output is recoverable by re-running the tool.
_CLEARED_TOOL_RESULT = _checkpoint.CLEARED_RESULT
# Results in the newest messages stay whole, and so do small ones.
_RECENT_MESSAGES = 6
_SMALL_RESULT_CHARS = 600

_MAX_ACTIVE_TOKENS: int = _history_window.DEFAULT_BUDGET

# The most characters of dropped messages that the model reads to summarize them.
_TRANSCRIPT_CHARS = 40_000


class TaskRecord:
    """Represents a single completed task in the session ledger."""

    def __init__(self, skill_name: str, user_query: str, summary: str):
        self.skill_name = skill_name
        self.user_query = user_query
        self.summary = summary

    def to_text(self) -> str:
        return f"[{self.skill_name}] {self.user_query} → {self.summary}"


class MemoryManager(HistoryRewindMixin):
    """Production-grade session memory for the Hachi agent.

    Responsibilities:
        - Maintain the active conversation history (messages sent to the LLM).
        - Track which skill is currently active.
        - Detect skill switches and trigger automatic compaction.
        - Maintain a persistent task ledger across the entire session.
        - Enforce a sliding window to cap raw message count.
        - Enqueue background fact-extraction jobs to the durable queue.
    """

    def __init__(
        self,
        max_active_messages: int = 200,
        max_active_tokens: int | None = None,
        job_queue: Any | None = None,
        llm_client: Any | None = None,
        *,
        context_window: int | Callable[[], int | None] | None = None,
    ):
        """Initialize the memory manager.

        Args:
            max_active_messages: Maximum number of raw messages before triggering
                                 sliding-window compaction. Prevents unbounded growth
                                 even within a single skill execution.
            max_active_tokens: Estimated-token budget for the active conversation history.
                               Compaction fires when ``estimate_token_count()`` exceeds
                               this value, even if the message count is still under
                               ``max_active_messages``.  An explicit value comes before the
                               ``HACHI_MAX_ACTIVE_TOKENS`` environment variable, and that
                               before the budget that fits *context_window*.
            job_queue: Optional durable JobQueue for background work.
                       sync_turn() requires a job queue; without one, memory extraction
                       is disabled and a WARNING is logged.
            llm_client: Optional shared LLM client.  When provided,
                        structured summaries reuse this client's already-open HTTP/TLS
                        connection.  Falls back to get_llm_client() when None.
            context_window: The most tokens that the model accepts, a function that finds
                            it out before the first turn, or None if that isn't known.
            strict_errors: When True (default), memory write errors are surfaced loudly
                           via the job queue failure pipeline instead of being swallowed.
                           Set to False only in tests or debugging scenarios.
        """
        self._history: list[Message] = []
        self._task_ledger: list[TaskRecord] = []
        self._active_skill: str | None = None
        self._skill_start_index: int = 0  # Index in _history where current skill began
        self._max_active_messages = max_active_messages
        # Token-based compaction budget.  Resolution order:
        #   1. Explicit constructor arg (highest priority)
        #   2. HACHI_MAX_ACTIVE_TOKENS env var
        #   3. The budget that fits the model's context window
        self._find_window: Callable[[], int | None] | None = None
        self._is_restored = False  # Whether the history can be longer than an open chat's.
        if max_active_tokens is not None:
            self._max_active_tokens: int = max_active_tokens
        elif env_val := read_env("HACHI_MAX_ACTIVE_TOKENS"):
            self._max_active_tokens = int(env_val)
        else:
            if callable(context_window):
                self._find_window, context_window = context_window, None
            self._max_active_tokens = _history_window.choose_budget(context_window)
        self._last_user_query: str = ""
        # What a client's conversation ends with and nobody answered.
        self._open_question = ""
        self._request: Message | None = None  # What the user asked for in the running turn.
        # Requests that stay below a checkpoint with steps of their own turn. A rewind to one
        # of them can't cut there.
        self._summed_up_ahead: list[Message] = []
        # The history and the number of finished tasks before that request.
        self._before_turn: tuple[list[Message], int] = ([], 0)
        self._notes_asked = False  # Whether the model was asked to note what it needs.
        self.job_queue = job_queue
        self.strict_errors: bool = True
        self._memory_writer: Any = None  # MemoryWriter; set by orchestrator for M1 write path
        # The provider this conversation uses, so its text goes to no other one (BB-1350).
        self.provider_id: str = ""
        # An AgentSession turns this off and extracts facts itself, because it knows who
        # wrote each message.
        self.extracts_each_turn: bool = True
        # Optional shared LLM client.  When set, _resolve_llm_client() returns it
        # instead of constructing a new instance via get_llm_client().
        self._llm_client: Any | None = llm_client
        # Guard against double-enqueuing a sliding-window compaction job.
        # Set to True when a generate_structured_summary job is in flight.
        # The next call to _sliding_window_compact() skips enqueueing a new job
        # while this flag is True, so the context can grow by at most one extra
        # window-size before the background job completes and the flag clears.
        # The flag is cleared by the background job wrapper _run_and_clear_summary_job().
        self._compaction_in_flight: bool = False
        # Concurrency: _history is mutated on the main turn thread (inside
        # _sliding_window_compact / add_message / etc.) and read-modified by the
        # background summary job (_run_and_clear_summary_job).  A plain Lock is
        # sufficient: no caller holds it while calling back into MemoryManager, so
        # there is no re-entrancy and therefore no deadlock risk.  Critical sections
        # are intentionally tiny (single list assignment or a short sentinel scan).
        self._history_lock: threading.Lock = threading.Lock()

    def set_memory_writer(self, writer: Any) -> None:
        """Bind a MemoryWriter for the M1 typed-node write path."""
        self._memory_writer = writer

    # ==========================================
    # Automatic Post-Turn Sync
    # ==========================================

    def sync_turn(
        self,
        user_content: str,
        assistant_content: str,  # noqa: ARG002 (an answer can repeat a file or a web page)
    ) -> None:
        """Look for facts in what the user typed in a completed turn, in the background.

        Args:
            user_content: The user's message.
            assistant_content: The answer, which is never read for facts (BB-391).
        """
        self.queue_fact_extraction(user_content)

    def queue_fact_extraction(
        self, typed: str, *, session_id: str = "", message_id: int = 0, has_reminder: bool = False
    ) -> None:
        """Look for facts in what the user typed, in a durable background job.

        Without a job queue nothing is extracted, and a warning says so.

        Args:
            typed: A message that the user typed. The text of attached files is left out.
            session_id: The conversation it belongs to, which each fact names as its source.
            message_id: The message, which each fact names too, or 0 if it isn't known.
            has_reminder: Whether Hachi changed a schedule because of it.
        """
        # Typed extraction writes the .og memory files through the MemoryWriter (BB-138).
        if self._memory_writer is None:
            return
        if self.job_queue is None:
            logger.warning(
                "Memory sync skipped: no job queue configured. "
                "Without a job queue, background fact extraction is disabled and "
                "memory write failures cannot be surfaced. Configure a job queue "
                "to enable the full memory pipeline."
            )
            return
        queue_fact_job(
            self.job_queue,
            typed,
            source=FactSource(session_id, message_id),
            provider_id=self.provider_id,
            has_reminder=has_reminder,
        )

    def write_episode(
        self, session_id: str, summary: str, keywords: list[str] | None = None
    ) -> None:
        """Write a session-close episode node to journal/<session_id>.og."""
        if self._memory_writer:
            self._memory_writer.write_episode(session_id, summary, keywords or [])

    # ==========================================
    # Public API
    # ==========================================

    @property
    def active_skill(self) -> str | None:
        """The name of the currently active .og skill, or None if no skill is loaded."""
        return self._active_skill

    @property
    def history(self) -> list[Message]:
        """The current active conversation history (what gets sent to the LLM).

        Returns a shallow snapshot copy taken under ``_history_lock`` so a
        concurrent background compaction can never hand back a partially
        rewritten list (BB-44).
        """
        with self._history_lock:
            return list(self._history)

    @property
    def task_ledger(self) -> list[TaskRecord]:
        """The full session task ledger (lightweight, never flushed)."""
        return self._task_ledger

    def add_message(self, message: Message, *, may_shorten: bool = True) -> None:
        """Append a message to the active history.

        If the user sends a new message, capture it as the latest query.
        Triggers sliding-window compaction when either the message count or the
        estimated token count exceeds the configured budgets.  The token check
        fires first so that a handful of very large messages (e.g. big tool
        outputs) cannot silently blow the provider context window before the
        count-based guard trips.

        Args:
            message: The :class:`~hachi.core.llm.Message` to append.
            may_shorten: Whether a history that is too long may be shortened now, which can call
                the model. Otherwise :meth:`prepare_for_turn` does it.
        """
        if message.role == "user" and isinstance(message.content, str):
            self.fit_restored()
            self._last_user_query = message.content
            if self._open_question:
                text = f"{self._open_question}\n\n{message.content}"
                message, self._open_question = Message(role="user", content=text), ""
            self._request = message
            self._before_turn = (list(self._history), len(self._task_ledger))

        # BB-44: hold the lock across the append so a concurrent background
        # compaction (apply_pending_compaction) can never interleave with it.
        with self._history_lock:
            self._history += [*note_before(message, self._history), message]
        if not may_shorten:
            return

        # Token-budget trigger (defense in depth before the message-count trigger).
        # Runs estimate_token_count() only after every message to keep the common path
        # cheap: the estimator is O(N) but N is bounded by _max_active_messages.
        if self._is_over_token_budget():
            self._sliding_window_compact()
            return

        # Message-count trigger, kept as secondary defense in depth.
        if len(self._history) > self._max_active_messages:
            self._sliding_window_compact()

    def drop_turn(self) -> None:
        """Go back to the conversation before the user's last message.

        A summary or a list of finished tasks from this turn can repeat the message, so they
        go too. The active skill stays.
        """
        history, finished_tasks = self._before_turn
        with self._history_lock:
            self._history = list(history)
            del self._task_ledger[finished_tasks:]
        self._skill_start_index = min(self._skill_start_index, len(self._history))
        self._last_user_query = ""
        self._request = None
        self._notes_asked = False

    def signal_skill_switch(self, new_skill_name: str) -> None:
        """Called when the agent loads a new .og skill via the load_skill tool.

        Does NOT compact immediately; it sets a pending flag instead.
        Compaction is deferred to apply_pending_compaction() which runs
        between turns, ensuring tool_use/tool_result pairs stay intact.

        Args:
            new_skill_name: The name of the newly loaded skill.
        """
        if self._active_skill is not None and self._active_skill != new_skill_name:
            self._pending_compaction = True
            self._pending_old_skill = self._active_skill

        self._active_skill = new_skill_name

    def apply_pending_compaction(self) -> bool:
        """Execute any deferred compaction.

        Must be called BETWEEN turns (after tool_results are safely in history,
        before the next LLM call).

        Returns:
            True if compaction was performed, False otherwise.
        """
        if not getattr(self, "_pending_compaction", False):
            return False

        self._pending_compaction = False
        old_skill = getattr(self, "_pending_old_skill", None)

        # BB-44: the boundary lookup, the old-messages read, and the final
        # reassignment must form ONE atomic critical section. Otherwise a
        # concurrent _sliding_window_compact() (which holds the same lock for
        # its own read-modify-write) can interleave and silently drop a
        # tool_use/tool_result pair.
        with self._history_lock:
            # Find where the old skill's messages end: everything before the
            # most recent user message is considered "old context"
            compact_boundary = self._find_safe_compact_boundary()
            if compact_boundary <= 0:
                return False

            # Extract old messages and build a compact summary
            old_messages = self._history[:compact_boundary]
            steps = _checkpoint.list_steps(old_messages, _checkpoint.BRIEF, self._steps_size)
            compact_text = f"[Compacted: previous task using skill '{old_skill}']\n{steps}"

            # Log to task ledger
            self._task_ledger.append(
                TaskRecord(
                    skill_name=old_skill or "unknown",
                    user_query=self._last_user_query,
                    summary=f"Completed using {old_skill}",
                )
            )

            # Replace old messages with a single compact message
            self._history = [
                Message(
                    role="user",
                    content=f"{_checkpoint.PREVIOUS_TASK_HEADER}\n{compact_text}",
                ),
                Message(
                    role="assistant",
                    content="Understood. Previous task context noted. Ready for the new task.",
                ),
            ] + self._history[compact_boundary:]

        self._skill_start_index = 2  # After the compact pair
        return True

    def _find_safe_compact_boundary(self) -> int:
        """Find the safe boundary index for compaction.

        We look backwards from the end to find the start of the most recent
        complete turn (user message that isn't a tool_result).
        This ensures we never split a tool_use/tool_result pair.
        """
        # Walk backwards to find the last "real" user message (not a tool_result)
        for i in range(len(self._history) - 1, -1, -1):
            msg = self._history[i]
            if msg.role == "user":
                if isinstance(msg.content, str):
                    # This is a real user message; compact everything before it
                    return i
                # If it's a list (tool_results), keep going back
        return 0

    @property
    def _skill_start_index(self) -> int:
        return getattr(self, "_skill_start_idx", 0)

    @_skill_start_index.setter
    def _skill_start_index(self, value: int):
        self._skill_start_idx = value

    def complete_current_task(self, result_summary: str) -> None:
        """Mark the current skill execution as complete and log it to the ledger.

        Called when the agent finishes a task and produces a final response.

        Args:
            result_summary: A brief summary of what was accomplished.
        """
        if self._active_skill:
            record = TaskRecord(
                skill_name=self._active_skill,
                user_query=self._last_user_query,
                summary=result_summary,
            )
            self._task_ledger.append(record)

    def get_context_header(self) -> str:
        """Generate a compact context header summarizing all previously completed tasks.

        This is prepended to the system prompt so the agent maintains continuity
        without carrying the full history of past tasks.

        Returns:
            A formatted string of the task ledger, or empty string if no tasks completed.
        """
        if not self._task_ledger:
            return ""

        lines = ["--- Previously Completed Tasks This Session ---"]
        for record in self._task_ledger:
            lines.append(f"• {record.to_text()}")
        lines.append("--- End of Previous Tasks ---\n")
        return "\n".join(lines)

    def estimate_token_count(self) -> int:
        """Rough estimate of current history token usage."""
        return _history_window.count_tokens(self._history)

    def _is_over_token_budget(self) -> bool:
        """Return whether the history is too long, apart from the request, which always stays."""
        request = [self._request] if self._request is not None else []
        others = self.estimate_token_count() - _history_window.count_tokens(request)
        return others > self._max_active_tokens

    def scale_to_budget(self, tokens: int) -> int:
        """Return a threshold for this history that was chosen for the default budget."""
        return tokens * self._max_active_tokens // _MAX_ACTIVE_TOKENS

    @property
    def _steps_size(self) -> int:
        """The most characters for the list of dropped steps, about an eighth of the budget."""
        return self._max_active_tokens // 2

    def clear_stale_tool_results(
        self, keep_recent_messages: int = _RECENT_MESSAGES, min_chars: int = _SMALL_RESULT_CHARS
    ) -> int:
        """Reclaim context by shrinking large tool outputs that the model can fetch again.

        Unlike the LLM-summary compaction, this drops NO messages and rewrites NO
        structure. It only replaces the *content* of oversized ``tool_result``
        blocks in older messages with their beginning and a note. Every ``tool_use`` keeps
        its paired ``tool_result`` (so the Anthropic API never 400s), and the model
        can re-run a tool if it needs the output again. It costs no tokens
        (no LLM call), so it runs as the cheap first line of defense before the lossy
        summary compaction.

        Args:
            keep_recent_messages: Never touch the most recent N messages; recent
                tool output is the most likely to still be needed.
            min_chars: Only clear tool_result contents larger than this (small
                results aren't worth the churn and re-fetch hint).

        Returns:
            The number of tool_result blocks cleared. It is 0 if nothing qualified, or if the
            model hasn't had the chance to write down what it needs from them.
        """
        if self._history and _checkpoint.asks_for_notes(self._history[-1]):
            return 0
        self._notes_asked = False
        clearable = list(self._find_clearable(keep_recent_messages, min_chars))
        for block, shorter in clearable:
            block["content"] = shorter
        return len(clearable)

    def _find_clearable(
        self, keep_recent_messages: int, min_chars: int
    ) -> Iterator[tuple[dict[str, Any], str]]:
        """Yield each older tool result that gets shorter, with its short form."""
        older = self._history[: max(0, len(self._history) - keep_recent_messages)]
        for msg in older:
            if not isinstance(msg.content, list):
                continue
            for block in msg.content:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                content = block.get("content")
                if not content or _checkpoint.is_cleared(content):
                    continue
                size = len(content) if isinstance(content, str) else len(str(content))
                shorter = _checkpoint.clear_result(content)
                if size > max(min_chars, len(shorter)):
                    yield block, shorter

    def _make_room(self) -> int:
        """Take out the finished steps, once the model has taken notes from their results.

        In the middle of a task this asks for the notes first, and makes room at the next
        step. Without notes it only shortens the old results.

        Returns:
            The number of results that were removed or shortened.
        """
        newest = self._history[-1]
        if _checkpoint.asks_for_notes(newest):
            return 0  # The model gets another try, and hasn't written them yet (BB-841).
        is_in_task = _checkpoint.has_tool_result(newest)
        if self._notes_asked and is_in_task and _checkpoint.has_text(self._history[-2]):
            before = len(self._history)
            with self._history_lock:
                self._history = _checkpoint.replace_noted_steps(self._history, self._steps_size)
            self._skill_start_index = min(self._skill_start_index, len(self._history))
            self._notes_asked = False
            return (before - len(self._history) + 1) // 2
        if self._notes_asked or not is_in_task:
            return self.clear_stale_tool_results()
        if any(self._find_clearable(_RECENT_MESSAGES, _SMALL_RESULT_CHARS)):
            _checkpoint.ask_for_notes(newest)
            self._notes_asked = True
        return 0

    def reset(self) -> None:
        """Full reset of the memory manager: clear the history and the ledger.

        Used when starting a completely new session.
        """
        self._history.clear()
        self._task_ledger.clear()
        self._active_skill = None
        self._skill_start_index = 0
        self._last_user_query = self._open_question = ""
        self._request = None
        self._summed_up_ahead = []
        self._before_turn = ([], 0)
        self._notes_asked = self._is_restored = False
        self._compaction_in_flight = False

    def prepare_for_turn(self) -> IterationState:
        """Run all per-iteration memory housekeeping; return state for the loop.

        Executes compaction, stale tool-result clearing, and tool-pair repair in
        a single call so the ExecutionLoop does not need to reach into internals.

        The token-budget check here acts as a second compaction site (the first is
        ``add_message``).  It catches the edge case where ``seed_history`` or direct
        ``_history`` manipulation bypasses ``add_message`` and the context arrives at
        turn-start already over budget.

        Returns:
            An :class:`~hachi.core.memory._conversation.IterationState` snapshot
            describing what housekeeping ran.
        """
        from hachi.core.memory._conversation import IterationState

        self._fit_to_window()
        compacted = False
        old_skill = "unknown"
        tool_results_cleared = 0
        history_repaired = 0

        if self.apply_pending_compaction():
            compacted = True
            old_skill = getattr(self, "_pending_old_skill", "unknown") or "unknown"

        # Token-budget trigger at turn start.  Catches histories loaded via
        # seed_history() or direct _history manipulation that bypassed add_message().
        # Also fires if the token budget was lowered between turns.
        if self._is_over_token_budget():
            self._sliding_window_compact()
            compacted = True

        if self.estimate_token_count() > self.scale_to_budget(_TOOL_RESULT_CLEAR_TOKENS):
            tool_results_cleared = self._make_room()

        history_repaired = self.repair_tool_pairs()

        return IterationState(
            compacted=compacted,
            old_skill=old_skill,
            tool_results_cleared=tool_results_cleared,
            history_repaired=history_repaired,
        )

    def complete_task(self, user_query: str, result: str) -> None:
        """Finish the current task: sync facts asynchronously and log to ledger.

        Args:
            user_query: The user's input that triggered this task.
            result:     The agent's final response (or a budget/suspend message).
        """
        if self.extracts_each_turn:
            self.sync_turn(user_query, result)
        self.complete_current_task(result[:100] if result else "Task completed")

    def repair_tool_pairs(self) -> int:
        """Ensure every tool_use block has a tool_result immediately after its assistant message.

        Scans history for assistant messages whose tool_use ids have no matching tool_result
        in the following user message, and injects a synthetic tool_result so the Anthropic
        API never rejects the request with a 400. Returns the number of synthetic results added.
        """
        repaired = 0
        i = 0
        while i < len(self._history):
            msg = self._history[i]
            if msg.role != "assistant" or not isinstance(msg.content, list):
                i += 1
                continue

            tool_use_ids = [
                b["id"] for b in msg.content if isinstance(b, dict) and b.get("type") == "tool_use"
            ]
            if not tool_use_ids:
                i += 1
                continue

            # Collect tool_result ids from the immediately following user message, if any.
            next_msg = self._history[i + 1] if i + 1 < len(self._history) else None
            answered: set[str] = set()
            if next_msg and next_msg.role == "user" and isinstance(next_msg.content, list):
                answered = {
                    b.get("tool_use_id", "")
                    for b in next_msg.content
                    if isinstance(b, dict) and b.get("type") == "tool_result"
                }

            missing = [tid for tid in tool_use_ids if tid not in answered]
            if missing:
                synthetic = [
                    {"type": "tool_result", "tool_use_id": tid, "content": "[result unavailable]"}
                    for tid in missing
                ]
                if next_msg and next_msg.role == "user" and isinstance(next_msg.content, list):
                    # Append to the existing tool_result message.
                    next_msg.content.extend(synthetic)
                else:
                    # Insert a new tool_result message right after.
                    self._history.insert(i + 1, Message(role="user", content=synthetic))
                repaired += len(missing)
            i += 1

        return repaired

    def seed_history(self, messages: list[Message]) -> int:
        """Replay prior-session messages into active history (resume support).

        Unlike :meth:`add_message`, this appends in bulk without firing the
        per-message sliding window. Callers are expected to pass an already
        bounded slice. The most recent user message (if any) is captured as the
        last query so context headers stay accurate.

        Args:
            messages: Chronologically ordered messages to prepend as context.

        Returns:
            The number of messages seeded.
        """
        if not messages:
            return 0

        self._history.extend(messages)
        for msg in reversed(messages):
            if msg.role == "user" and isinstance(msg.content, str):
                self._last_user_query = msg.content
                break
        return len(messages)

    def restore_conversation(self, messages: list[Message]) -> int:
        """Start from a saved conversation, which :meth:`fit_restored` shortens if necessary.

        Args:
            messages: The conversation so far, oldest first.

        Returns:
            How many messages the history got.
        """
        self._is_restored = True
        return self.seed_history(messages)

    def fit_restored(self) -> None:
        """Keep as much of a restored conversation as an open chat keeps.

        The next message of the user does this, and not the start of the agent. A server such
        as Ollama has to load the model before it says how much the model accepts.
        """
        if not self._is_restored:
            return
        self._is_restored = False
        self._fit_to_window()
        with self._history_lock:
            self._history[:] = _checkpoint.shorten_saved(
                self._history, self._max_active_messages, self._max_active_tokens
            )

    def hold_conversation(self, messages: list[Message]) -> None:
        """Start from a conversation that the client keeps, and don't compact it.

        The limits on the active history grow by its size, so they apply to what is added
        after it. A summary would replace words that the client sends again next time.

        A message at the end that has no answer, such as a document, becomes the beginning of
        the next one.

        Args:
            messages: The conversation so far, oldest first.
        """
        self._fit_to_window()
        self._find_window = None  # The limits below are for this conversation only.
        self.seed_history(messages)
        self._max_active_messages += len(messages)
        self._max_active_tokens += self.estimate_token_count()
        self._open_question = take_open_question(self._history)

    def _fit_to_window(self) -> None:
        """Find out how much the model accepts, and size the history for it.

        A server that doesn't say it now is asked again before the next call to the model.
        """
        if self._find_window is None:
            return
        window = self._find_window()
        self._max_active_tokens = _history_window.choose_budget(window)
        if window is not None:
            self._find_window = None

    def _sliding_window_compact(self) -> None:
        """Put a checkpoint in the place of the middle of a history that is over a limit.

        The first question and its answer stay, the newest messages stay, up to half of the
        limits, and the request that the agent works on stays wherever it is (BB-466). The cut
        never separates a tool call from its result.

        The checkpoint lists the dropped steps at once. With a job queue, a background job
        then adds a summary that the model writes. Without one, the summary is written here.
        """
        if not self._is_over_token_budget() and (
            len(self._history) <= self._max_active_messages or self._compaction_in_flight
        ):
            return  # The number of messages can wait until the last summary is written.
        history = self._history
        start = _history_window.count_opening(history, self._max_active_tokens)
        recent = _history_window.count_recent(
            history, self._max_active_messages, self._max_active_tokens
        )
        cut = self._find_safe_sliding_boundary(len(history) - recent)
        request = [message for message in history[start:cut] if message is self._request]
        dropped = [message for message in history[start:cut] if message is not self._request]
        if not dropped:
            return
        if request and history[cut - 1] is not request[0]:
            self._summed_up_ahead += request

        if self.job_queue:
            self._queue_summary(dropped)
            summary = _checkpoint.PLACEHOLDER
        else:
            summary = self._generate_structured_summary(dropped)
        steps = _checkpoint.list_steps(dropped, _checkpoint.BRIEF, self._steps_size)
        checkpoint = Message(role="user", content=_checkpoint.write_checkpoint(summary, steps))

        with self._history_lock:
            self._history = place_checkpoint(
                history[:start], checkpoint, [*request, *history[cut:]]
            )
        self._skill_start_index = min(self._skill_start_index, len(self._history))
        if self._is_over_token_budget():
            logger.warning(
                "The newest messages alone are over the token budget (%d): about %d tokens.",
                self._max_active_tokens,
                self.estimate_token_count(),
            )

    def _queue_summary(self, dropped: list[Message]) -> None:
        """Let a background job summarize *dropped*, unless one is still at work."""
        from hachi.jobs.queue import Job, JobStatus

        if self._compaction_in_flight:
            logger.debug("A summary is still being written, so this checkpoint gets none")
            return
        self._compaction_in_flight = True
        trace = current_trace()
        summary_job = Job(
            job_id="",
            name="generate_structured_summary",
            status=JobStatus.PENDING,
            func=self._run_and_clear_summary_job,
            args=(dropped,),
            job_type="background",
            session_id=trace.session_id if trace else None,
        )
        try:
            self.job_queue.enqueue(summary_job)
        except Exception as enqueue_err:
            logger.error("Failed to enqueue summary job: %s", enqueue_err)
            self._compaction_in_flight = False  # allow retry next window

    def _find_safe_sliding_boundary(self, candidate_cut: int) -> int:
        """Return the latest cut index <= candidate_cut that splits no tool_use/tool_result pair.

        A cut is unsafe when any message at index >= candidate_cut is a tool_result
        whose corresponding tool_use sits at index < candidate_cut (i.e., would be
        dropped).  We walk backward from candidate_cut until we find an index where
        all tool_use blocks in the retained window [cut:] have a matching tool_result
        also in [cut:].

        The algorithm is a single O(N·B) forward pass, so it avoids rescanning the
        retained slice at every step of the backward walk:
          1. Scan the *entire* history once to build a lookup of every
             ``tool_use_id → message index`` and ``tool_result tool_use_id → message
             index`` pair.
          2. For each tool_result at message index ``r``, find the index ``u`` of its
             paired tool_use.  The minimum safe cut is ``min(u, r) + 1``; any cut
             *before* ``u`` would orphan the result.
          3. Walk backward from ``candidate_cut`` to ``0`` and stop at the first index
             that satisfies all pair constraints.  This walk is at most O(N) because
             the lookup was already built.

        Args:
            candidate_cut: The initially desired cut index.

        Returns:
            A safe cut index in the range [0, candidate_cut].
        """
        history = self._history

        # --- single forward pass to index all tool_use / tool_result positions ---
        # tool_use_id → message index where the tool_use block appears
        tool_use_index: dict[str | None, int] = {}
        # For each tool_result: (tool_use_id, message_index)
        tool_result_pairs: list[tuple[str | None, int]] = []

        for idx, msg in enumerate(history):
            content = msg.content
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "tool_use":
                    tool_use_index[block.get("id")] = idx
                elif btype == "tool_result":
                    tool_result_pairs.append((block.get("tool_use_id"), idx))

        # For each tool_result, the cut must be <= the index of its paired tool_use
        # so that both tool_use and tool_result land in the retained slice [cut:].
        # ``min_cut_for_pair[r_idx]`` = minimum cut value to keep result r_idx safe.
        # A cut is safe when cut <= min(tool_use_idx, result_idx) for every pair
        # where the tool_use exists in the history.
        # Equivalently, for a given cut, the pair is safe when:
        #   tool_use_idx >= cut  (tool_use is in retained slice)
        # So we need: cut <= tool_use_idx for all pairs whose result index >= cut.
        #
        # To find the *largest* cut <= candidate_cut that satisfies all constraints,
        # compute for each candidate cut value whether any pair is violated, walking
        # backward from candidate_cut.  We stop at the first safe position.
        #
        # Because the number of violated pairs only grows as cut decreases, we can
        # break early the moment _is_safe_cut() returns True.

        def _is_safe_cut(cut: int) -> bool:
            """O(P) where P = number of tool_result blocks (not O(N))."""
            for uid, r_idx in tool_result_pairs:
                if r_idx < cut:
                    # This result is not in the retained slice, so it is not relevant.
                    continue
                u_idx = tool_use_index.get(uid)
                if u_idx is None:
                    # Paired tool_use not found in history at all; treat as safe
                    # (can't do better, and the API would have rejected it already).
                    continue
                if u_idx < cut:
                    # tool_use would be dropped but its result would be retained.
                    return False
            return True

        cut = candidate_cut
        while cut > 0 and not _is_safe_cut(cut):
            cut -= 1
        return cut

    def _resolve_llm_client(self) -> Any:
        """Return the LLM client to use for background memory operations.

        Prefer the injected shared client (set at construction time
        by the orchestrator) so all memory ops reuse the same connection pool as the
        main execution loop.  Falls back to get_llm_client() when no client was
        injected (e.g. in tests or legacy callers).

        Returns:
            A client with a .generate() method, or None when the configured provider
            isn't usable.
        """
        if self._llm_client is not None:
            return self._llm_client
        from hachi.core.memory._llm_client import get_llm_client

        return get_llm_client()

    # Sentinel substring embedded in the placeholder checkpoint content.
    # There is at most one placeholder in flight at a time (enforced by
    # _compaction_in_flight), so this substring is sufficient to locate it.
    _COMPACTION_PLACEHOLDER_SENTINEL: str = "[Context compacted asynchronously."

    def _run_and_clear_summary_job(self, messages: list) -> None:
        """Background job wrapper: generate a structured summary then apply it back.

        Generates the real structured summary via ``_generate_structured_summary``,
        then replaces the placeholder checkpoint that ``_sliding_window_compact``
        inserted into ``_history`` with the real checkpoint content.

        Concurrency contract:
          - This method runs on the background worker thread.
          - ``_history`` is mutated by the main turn thread while this runs.
          - We hold ``_history_lock`` only during the tiny read-modify of the
            placeholder scan + content replace.  The LLM call (potentially seconds)
            runs outside the lock so the main thread is never stalled.
          - Replacing ``.content`` on a Message already in ``_history`` is safe: the
            object identity is stable across list reassignments on the main thread, but
            we locate it by sentinel match under the lock to avoid races where the list
            was rebuilt (re-compaction).  If the placeholder is gone, we skip silently.

        Correctness semantics:
          - ``_compaction_in_flight`` is cleared unconditionally in ``finally`` so a
            failure never permanently blocks future compactions.
          - If the placeholder checkpoint was already removed by a subsequent
            compaction before this job ran, the apply-back is a no-op (logged at
            DEBUG).  We never append a stray summary in that case.
          - The job returns nothing, because the job queue saves what a job returns, and the
            summary repeats what the user said.
        """
        try:
            summary = self._generate_structured_summary(messages)
            self._apply_summary_to_history(summary)
        finally:
            self._compaction_in_flight = False

    def _apply_summary_to_history(self, summary: str) -> None:
        """Replace the placeholder checkpoint in ``_history`` with ``summary``.

        Scans ``_history`` under ``_history_lock`` for the single placeholder
        checkpoint identified by ``_COMPACTION_PLACEHOLDER_SENTINEL``.  When found,
        puts the summary in its place in ``.content``. The list of steps stays.  If the
        placeholder is absent (history was re-compacted since the job was enqueued),
        logs at DEBUG and returns without side-effects.

        Args:
            summary: The real structured summary string from ``_generate_structured_summary``.
        """
        with self._history_lock:
            for msg in self._history:
                if (
                    isinstance(msg.content, str)
                    and self._COMPACTION_PLACEHOLDER_SENTINEL in msg.content
                ):
                    msg.content = _checkpoint.fill_placeholder(msg.content, summary)
                    logger.debug("Compaction summary applied back to live history checkpoint.")
                    return
        # Placeholder absent: a subsequent compaction replaced the history list.
        # This is normal under high-throughput: skip gracefully.
        logger.debug(
            "Compaction summary job completed but placeholder checkpoint was no longer "
            "present in history (re-compacted). Summary discarded."
        )

    def _generate_structured_summary(self, messages: list) -> str:
        """Produce a structured checkpoint from dropped conversation messages.

        The summary follows a fixed template that preserves:
          - Active Task: what the user most recently asked for
          - Completed Actions: what was done, which tools, outcomes
          - Active State: modified files, working directory, test status
          - Key Decisions: technical choices and rationale
          - Blocked: unresolved errors with exact messages

        Falls back to a minimal notice if the LLM call fails.

        Args:
            messages: The dropped Message objects to summarize.

        Returns:
            A structured summary string.
        """
        transcript = _checkpoint.list_steps(messages, _checkpoint.FULL, _TRANSCRIPT_CHARS)

        # prose: off
        template = (
            "Summarize this dropped conversation segment into a structured checkpoint.\n"
            "Output ONLY these sections (skip any that have no content):\n\n"
            "## Active Task\n[The user's most recent request — quote verbatim if possible]\n\n"
            "## Completed Actions\n[Numbered list: what was done, which tool was used, "
            "the outcome, with every name, number, and path that later work can need]\n\n"
            "## Active State\n[Working directory, modified files, branch, test status if "
            "mentioned]\n\n"
            "## Key Decisions\n[Technical decisions made and WHY]\n\n"
            "## Blocked\n[Any unresolved errors — include exact error messages]\n\n"
            f"Conversation transcript:\n{transcript}"
        )

        try:
            from hachi.core.llm import Message as LLMMessage
            from hachi.core.llm import was_declined

            client = self._resolve_llm_client()
            if client is None:
                return "[Context compacted. Relevant facts were flushed to Long-Term Memory.]"
            response = client.generate(
                messages=[LLMMessage(role="user", content=template)],
                system_prompt=(
                    "You are a context summarization agent. "
                    "Output ONLY the structured summary. Do NOT answer questions. "
                    "Do NOT add commentary. Be concise, but never leave out a result."
                ),
            )
            # prose: on
            summary = response.content.strip()
            if summary and not was_declined(response):
                return summary
            logger.warning("The model wrote no summary (stop_reason=%s)", response.stop_reason)
            return "[Context compacted. Relevant facts were flushed to Long-Term Memory.]"
        except Exception:
            logger.warning("Structured summary generation failed, using fallback")
            return "[Context compacted. Relevant facts were flushed to Long-Term Memory.]"
