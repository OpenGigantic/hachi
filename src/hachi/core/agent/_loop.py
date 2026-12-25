"""Autonomous Execution Loop (ReAct / Tool-Calling).

This module implements the core reasoning engine for Hachi. It manages the continuous
cycle of observing the environment, reasoning via the LLM, and executing tools until the
assigned task is completed.

Uses the MemoryManager to manage context across skill switches.

Each execution takes an immutable TurnContext instead of mutating base_system_prompt,
so concurrent sessions and turns don't share mutable state.

Concurrency and caching:
    Tool thread pool: The pool uses max_workers=4. The chat lock from the
        gateway/orchestrator layer is NOT held across tool dispatch, so the anyio
        thread pool is not exhausted.
    Prompt caching: cache breakpoints are anchored on the stable brain/.og prefix through
        the TurnContext cacheable_system / dynamic_system split (see _system_blocks()).
        With a TurnContext the cacheable prefix never changes between turns (only the
        dynamic tail with time and recall varies), so Anthropic's cache hits the large
        stable prefix on every turn after the first. The fallback path (no TurnContext)
        returns the full prompt as a single cacheable block. That is correct but caches
        less, so callers should always supply a TurnContext.
"""

import concurrent.futures
import contextlib
import itertools
import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from hachi.core.agent import _safety_guards, _spend_guard, _turn_outcome
from hachi.core.agent._answer_room import AnswerRoom
from hachi.core.agent._retry_wait import describe_retry, plan_retry
from hachi.core.agent._tool_arguments import prepare_arguments
from hachi.core.agent._tool_results import TOOL_RESULT_CHARS, TOOL_THREAD_PREFIX, ToolResultBlocks
from hachi.core.agent._turn_context import TurnContext
from hachi.core.agent._turn_outcome import INCOMPLETE_RESULT_PREFIX, unfinished_note
from hachi.core.agent._unfinished_calls import ChatCalls
from hachi.core.agent._unknown_tools import answer_unknown_tool
from hachi.core.events import (
    BUDGET_EXCEEDED,
    BUDGET_UNENFORCED,
    LLM_RETRY,
    SESSION_ITERATION_LIMIT,
    SESSION_TIME_LIMIT,
    TOOL_RESULT_PREVIEW_MAX,
)
from hachi.core.llm import (
    BaseLLMClient,
    LLMResponse,
    LoggedRequest,
    Message,
    ModelCallStoppedError,
    ToolCall,
    may_pass,
    pause,
    repair_json,
    repair_text,
    stop_requested,
    stoppable_by,
    stream_well_formed,
    tool_use_history_block,
)
from hachi.core.obs.trace import (
    TraceContext,
    attach_otel_context,
    copy_otel_context,
    detach_otel_context,
)
from hachi.core.obs.tracing import span
from hachi.core.security import ToolAccess, truncate_guarded

logger = logging.getLogger(__name__)

_LLM_RETRY_BASE_DELAY = 1.0

# Tool-output compression: cap text results before they enter history.
# Large tool outputs (e.g. full file contents, long web pages) are truncated to
# this limit and suffixed with a char-count note so the model knows data was elided.
_TOOL_OUTPUT_MAX_CHARS: int = TOOL_RESULT_CHARS

# Pre-generation context trim: if estimated token count is still above this
# threshold AFTER the standard per-iteration housekeeping (prepare_for_turn), run
# a second, more aggressive clear_stale_tool_results pass before the LLM call.
# Positioned above _TOOL_RESULT_CLEAR_TOKENS (12 000) to avoid redundant sweeps.
_PRE_GEN_TRIM_THRESHOLD: int = 16_000


def _compress_tool_output(text: str, max_chars: int = _TOOL_OUTPUT_MAX_CHARS) -> str:
    """Truncate an oversized text tool result.

    If *text* is within *max_chars*, it is returned unchanged. If it exceeds the
    limit, the excess is dropped and a one-line note is appended so the model
    knows the output was cut. Non-tool (ToolResultBlocks) paths never call this.
    """
    return truncate_guarded(text, max_chars)


class AgentException(Exception):
    """Base exception for agent execution errors."""

    pass


class SuspendWorkflow(Exception):
    """Signal that the agent loop should suspend and wait for an external trigger.

    The loop catches this exception, ends the current turn cleanly, and surfaces
    the wait condition to the gateway layer for RunState persistence and registry
    arming.
    """

    def __init__(self, reason: str, wait_kind: str = "user", wait_key: str = "") -> None:
        self.reason = reason
        self.wait_kind = wait_kind
        self.wait_key = wait_key
        super().__init__(reason)


class _StreamCancelled(Exception):
    """Internal sentinel: the cancel flag fired during streaming.

    Never propagates beyond _stream_generate / run(); caught immediately to
    commit the partial text and return a user-cancel result.
    """

    def __init__(self, partial_text: str) -> None:
        self.partial_text = partial_text
        super().__init__(partial_text)


class _StreamTimedOut(Exception):
    """Internal sentinel: the wall-clock deadline fired during streaming.

    Never propagates beyond _stream_generate / run(); caught immediately to
    commit the partial text and return a time-limit result.
    """

    def __init__(self, partial_text: str) -> None:
        self.partial_text = partial_text
        super().__init__(partial_text)


class ToolRegistry:
    """Manages the registration and execution of agentic tools.

    Separates the tool schemas (for the LLM) from the actual Python implementations.
    """

    def __init__(self, access: ToolAccess | None = None) -> None:
        self.access = access or ToolAccess("unrestricted")
        self._tools: dict[str, Callable[..., Any]] = {}
        self._schemas: list[dict[str, Any]] = []
        # tool_name -> lazy-loading group. Default "core" means a tool is always
        # sent unless the orchestrator explicitly reclassifies it, so a forgotten
        # tool fails safe (visible/callable) rather than silently hidden.
        self._groups: dict[str, str] = {}
        self._replaceable: dict[str, bool] = {}
        self.server_tools: object = None  # What ``hachi.core.mcp`` registered here.

    def register(
        self,
        schema: dict[str, Any],
        func: Callable[..., Any],
        group: str = "core",
        *,
        is_replaceable: bool = False,
    ) -> bool:
        """Register a new tool; refuses to overwrite an existing tool name (BB-366).

        Args:
            schema: The JSON Schema definition of the tool (Anthropic/OpenAI format).
            func: The actual Python callable that executes the tool.
            group: Lazy-loading group; "core" tools are always sent to the model,
                   others are sent only when their group is active for the turn.
            is_replaceable: Whether a tool of Hachi that comes later gets the name (BB-534).

        Returns:
            ``True`` if the tool was registered, ``False`` if *tool_name* already exists.
        """
        tool_name = schema.get("name")
        if not tool_name:
            raise ValueError("Tool schema must contain a 'name' field.")
        if tool_name in self._tools and (is_replaceable or not self._replaceable[tool_name]):
            logger.warning("ToolRegistry: refusing to overwrite existing tool %r", tool_name)
            return False

        self.unregister([tool_name])  # The model must not see the description of another tool.
        self._replaceable[tool_name] = is_replaceable
        self._tools[tool_name] = func
        self._schemas.append(schema)
        self._groups[tool_name] = group
        return True

    def update_handler(self, tool_name: str, func: Callable[..., Any]) -> bool:
        """Replace the callable for an already-registered tool without touching its schema.

        Used by sub-agent builders to rebind a tool to a scoped resource (e.g. a
        role-filtered ``SkillEngine``) without duplicating the schema in
        ``_schemas``.  Calling :meth:`register` for an already-registered tool
        would append the schema a second time, causing the model to see duplicate
        tool definitions.

        Args:
            tool_name: The ``name`` field of the tool to update.
            func:      The new callable to bind.

        Returns:
            ``True`` if the tool was found and updated; ``False`` if it was not
            registered (no-op in that case).
        """
        if tool_name not in self._tools:
            return False
        self._tools[tool_name] = func
        return True

    def unregister(self, tool_names: Iterable[str]) -> int:
        """Remove the named tools from the registry (handlers, schemas, groups).

        Used to tear down an MCP server's tools when that server is disabled or
        deleted at runtime, so the model can no longer call them without a
        gateway restart.  Unknown names are ignored (no-op per name).

        Args:
            tool_names: The exact (namespaced) tool names to remove, e.g.
                ``{"gmail_send_email", "gmail_list_inbox"}``.

        Returns:
            The number of tools actually removed.
        """
        targets = set(tool_names)
        if not targets:
            return 0
        removed = 0
        for name in targets:
            if self._tools.pop(name, None) is not None:
                removed += 1
            self._groups.pop(name, None)
            self._replaceable.pop(name, None)
        if removed:
            self._schemas = [s for s in self._schemas if s.get("name") not in targets]
        return removed

    def classify(
        self,
        core_names: set[str],
        group_by_name: dict[str, str],
        prefix_groups: dict[str, str] | None = None,
        default: str = "core",
    ) -> None:
        """Stamp lazy-loading groups by tool name, applied once after registration.

        Resolution order (first match wins):
        1. ``core_names`` → ``"core"``
        2. ``group_by_name`` exact match → mapped group
        3. ``prefix_groups`` prefix match → mapped group (longest prefix wins)
        4. Tools already tagged with an explicit non-core group are left intact
        5. Everything else (or tools still at the ``register`` default of "core") → ``default``

        Args:
            core_names: Tool names that should be in the "core" (always-on) group.
            group_by_name: Exact name → group mapping for statically-known tools.
            prefix_groups: Prefix → group mapping, e.g. ``{"google_": "google"}``.
            default: Group assigned to any otherwise-unclassified tool.
        """
        for name in self._tools:
            if name in core_names:
                self._groups[name] = "core"
            elif name in group_by_name:
                self._groups[name] = group_by_name[name]
            elif self._groups.get(name, "core") == "core":
                # Only reclassify tools that haven't been given an explicit group.
                if prefix_groups:
                    # Longest matching prefix wins to avoid ambiguity.
                    match = max(
                        (p for p in prefix_groups if name.startswith(p)),
                        key=len,
                        default=None,
                    )
                    if match:
                        self._groups[name] = prefix_groups[match]
                        continue
                self._groups[name] = default

    def reclassify_by_prefix(self, prefix_groups: dict[str, str]) -> None:
        """Move tools whose names match a given prefix into a new group.

        Designed as a post-``classify`` step for dynamically-discovered tool
        namespaces (e.g. MCP servers) whose prefixes are not known at boot-classify
        time.  Longest prefix wins when multiple prefixes match the same name.

        BB-32: MCP tools land in the ``"integrations"`` default group (never
        activated), making them invisible to the LLM.  This method lets the
        orchestrator relocate them into the ``"mcp"`` group immediately after
        classify, so ``get_schemas(active_groups={"mcp"})`` exposes them.

        Args:
            prefix_groups: Mapping of prefix string → group name, e.g.
                ``{"demo_": "mcp", "context7_": "mcp"}``.  An empty dict is a
                no-op.
        """
        if not prefix_groups:
            return
        for name in self._tools:
            match = max(
                (p for p in prefix_groups if name.startswith(p)),
                key=len,
                default=None,
            )
            if match is not None:
                self._groups[name] = prefix_groups[match]

    def available_groups(self) -> set[str]:
        """Return the set of groups currently in use (for system-prompt listing)."""
        return set(self._groups.values())

    def get_schemas(self, active_groups: set[str] | None = None) -> list[dict[str, Any]]:
        """Retrieve tool schemas.

        ``active_groups=None`` returns every schema (backward-compatible default used
        by sub-agents and existing callers). Otherwise returns "core" plus the active
        groups, so the model only sees the lazily-loaded tools it has unlocked.

        Duplicates by tool name are dropped (first registration wins) so the
        Anthropic API never receives a ``tools: Tool names must be unique`` error.
        """
        if active_groups is None:
            candidates = self._schemas
        else:
            allowed = {"core"} | active_groups
            candidates = [
                s for s in self._schemas if self._groups.get(s.get("name"), "core") in allowed
            ]
        seen: set[str] = set()
        result: list[dict[str, Any]] = []
        for schema in candidates:
            name = schema.get("name")
            if name and name not in seen:
                seen.add(name)
                result.append(schema)
        return result

    def execute(self, tool_call: ToolCall) -> Any:
        """Execute a tool requested by the LLM.

        Args:
            tool_call: The ToolCall object containing the name and arguments.

        Returns:
            The execution result (stringified for LLM ingestion).

        Raises:
            ValueError: If ``tool_call.parse_error`` is set (BB-54). The
                provider's tool-call argument JSON was malformed or truncated
                (e.g. a max_tokens cutoff mid-tool-call), so ``input`` is not a
                trustworthy reconstruction of the model's intent. Raising here
                (instead of running the tool with empty/partial args) routes
                through the existing is_error=True tool_result path in
                ``ExecutionLoop.run`` / ``_execute_single_tool``.
        """
        if tool_call.parse_error:
            raise ValueError(f"Tool call '{tool_call.name}' rejected: {tool_call.parse_error}")

        if tool_call.name not in self._tools:
            texts = {item["name"]: str(item.get("description", "")) for item in self._schemas}
            return answer_unknown_tool(tool_call.name, self._groups, texts)

        func = self._tools[tool_call.name]
        if (refusal := self.access.tier_refusal(tool_call.name, func)) is not None:
            return refusal
        schema = next((item for item in self._schemas if item["name"] == tool_call.name), {})
        arguments = prepare_arguments(func, tool_call.input, schema)
        if (refusal := self.access.refusal(tool_call.name, func, arguments)) is not None:
            return refusal
        return func(**arguments)  # The loop handles a suspension, and tells the model of an error.


class ExecutionLoop:
    """The main autonomous execution orchestrator.

    Manages the conversation state via MemoryManager and handles the LLM's
    multi-step tool interactions with automatic context compaction.
    """

    # Hard token ceiling applied even when max_tokens=0 (unlimited opt-in budget).
    # Prevents true runaway generation; intentionally large, so it only caps an undetected
    # infinite tool-loop. It counts from the last message of a person (BB-706).
    _TOKEN_SAFETY_CEILING: int = 2_000_000
    _ask_before_guard: _safety_guards.AskBeforeGuard = _safety_guards.AskBeforeGuard(None, None)

    def __init__(
        self,
        llm_client: BaseLLMClient,
        registry: ToolRegistry,
        memory,
        base_system_prompt: str = "",
        on_event: Callable[..., None] | None = None,
        skill_engine=None,
        cost_tracker=None,
        max_cost_usd: float = 0.0,
        max_tokens: int = 0,
        max_cost_per_turn: float = 0.0,
        max_tokens_per_turn: int = 0,
        max_wall_seconds: float = 600.0,
        router=None,
        routing_store=None,
    ):
        """Initialize the execution loop.

        Args:
            llm_client: The LLM provider (e.g., AnthropicClient).
            registry: The registry containing all available tools.
            memory: The MemoryManager for intelligent history management.
            base_system_prompt: The base system instructions (from brain.og + skill awareness).
            on_event: Optional callback invoked during execution for UI rendering.
                      Signature: on_event(event_type: str, data: dict)
                      Event types: "thinking", "tool_call", "tool_result", "text_chunk",
                      "compaction"
            skill_engine: Optional SkillEngine for usage tracking on load_skill calls.
            cost_tracker: Optional CostTracker whose totals the cost and token caps check.
            max_cost_usd: Per-session cost cap in USD (0 = unlimited).
            max_tokens: Per-session token cap (0 = unlimited).
            max_cost_per_turn: Per-turn cost cap in USD (0 = unlimited). Stops the
                agent mid-turn if a single user message would cost more than this.
            max_tokens_per_turn: Per-turn token cap (0 = unlimited). Stops the agent
                mid-turn if a single user message would consume more than this.
            max_wall_seconds: Wall-clock timeout for a single run() call in seconds.
                Always on (default 600 s = 10 min). Set to a positive value to cap
                long-running turns independent of iteration count or token budgets.
                Set to 0 to disable (not recommended; leaves only the iteration cap).
            router: Optional :class:`~hachi.core.llm.ModelRouter`.  When
                provided, tools and future slices may call ``router.select(capability)``
                for capability-aware routing.  When ``None`` (default), the loop behaves
                as if no router existed: ``llm_client`` is the only client used.
            routing_store: Optional :class:`~hachi.gateway.routing_store.RoutingConfigStore`.
                When provided, the loop pulls a new :class:`RoutingSnapshot` from the
                store at each turn boundary if the store's version is newer than the
                last-applied version.  ``None`` disables hot-reload (back-compat).
        """
        self.llm_client = llm_client
        self.registry = registry
        self.memory = memory
        self.base_system_prompt = base_system_prompt
        self.on_event = on_event or (lambda *a, **kw: None)
        self.skill_engine = skill_engine
        self.cost_tracker = cost_tracker
        self._calls = ChatCalls(lambda: self.cost_tracker, self._refuse_next_call)
        # Optional ModelRouter. When None, the loop uses llm_client directly (back-compat).
        self.router = router
        # Optional hot-reload store; None disables snapshot polling.
        self.routing_store = routing_store
        # Version of the last routing snapshot adopted; 0 = none. The boot raises it to the
        # version from before it read the settings, or an older routing would replace them.
        self._applied_routing_version: int = 0
        # Per-turn LLM client: resolved at run() start via router.select() when a router
        # is present; falls back to llm_client for back-compat when router is None.
        self._turn_client: BaseLLMClient = llm_client
        # Per-session safety caps (0 = unlimited). Enforced between iterations so a
        # runaway tool-calling loop can't silently drain the user's API budget.
        self.max_cost_usd = max_cost_usd
        self.max_tokens = max_tokens
        # Per-turn safety caps (0 = unlimited). Enforced after each LLM call within
        # a single run() invocation so a runaway tool-calling sequence within one
        # user message can't exhaust the user's API budget.
        self.max_cost_per_turn = max_cost_per_turn
        self.max_tokens_per_turn = max_tokens_per_turn
        # Wall-clock timeout per run() call (always on; 0 disables).
        self.max_wall_seconds: float = max_wall_seconds
        self.max_tool_calls_per_turn: int = _safety_guards.DEFAULT_MAX_TOOL_CALLS_PER_TURN
        self.per_tool_timeout_seconds: float = _safety_guards.DEFAULT_PER_TOOL_TIMEOUT_SECONDS
        # Baseline snapshot taken at the start of each run(); used to compute deltas.
        self._turn_tokens_start: int = 0
        self._turn_cost_start: float = 0.0
        self._current_turn_context: TurnContext | None = None
        # Tool groups unlocked for the current turn (besides always-on "core").
        # Reset each run(); mutated when the model calls use_tools / load_skill.
        self._active_groups: set[str] = set()
        # BB-32: groups that are ALWAYS active for this session (e.g. "mcp").
        # They are merged into _active_groups at the top of every run() so the
        # LLM never loses sight of them between turns.
        self._persistent_groups: set[str] = set()
        # Cooperative cancel: set by cancel(); checked at the top of each iteration.
        self._cancel_event: threading.Event = threading.Event()
        # Text accumulated across iterations (for partial output on cancel).
        self._partial_text: list[str] = []
        # Thread pool for parallel tool execution within a batch.
        # max_workers=4 is conservative for I/O-bound tools; does not starve other
        # concurrent sessions since each session's loop uses its own pool.
        self._tool_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix=TOOL_THREAD_PREFIX
        )
        # Emitted once per ExecutionLoop instance when no budget is configured (budget nudge).
        self._nudge_emitted: bool = False
        # Per-run wall-clock deadline (monotonic); set at the top of run(), cleared at end.
        self._wall_deadline: float | None = None
        self._ask_before_guard = _safety_guards.AskBeforeGuard(None, None)

    def configure_ask_before(self, policy: object, approver: object) -> None:
        """Attach an ``AskBeforePolicy`` and ``ActionApprover`` to this loop."""
        self._ask_before_guard = _safety_guards.AskBeforeGuard(policy, approver)  # type: ignore[arg-type]

    def _execute_single_tool(
        self,
        tool_call: ToolCall,
        _otel_ctx: Any = None,
        _trace_ctx: "TraceContext | None" = None,
    ) -> tuple[Any, bool, "SuspendWorkflow | None"]:
        """Execute one tool call and return (result, is_error, suspend_exc_or_None).

        Designed to run inside the thread pool.  ``SuspendWorkflow`` is returned
        as a value (not re-raised) so the caller can collect all futures before
        deciding whether to suspend.

        Args:
            tool_call:   The tool invocation to execute.
            _otel_ctx:   OTel context captured on the calling thread (before
                         submit) so ``tool.call`` spans nest UNDER ``agent.turn``
                         across the thread boundary. Without it, tool spans lose
                         their parent.
            _trace_ctx:  :class:`~hachi.core.obs.trace.TraceContext` to re-bind
                         inside the worker so correlated logging and event-stamping
                         work even after the hand-off.
        """
        # Re-attach the OTel context captured on the submitting thread so spans
        # opened inside the pool are children of the agent.turn root span.
        otel_token = attach_otel_context(_otel_ctx)
        # Re-bind the TraceContext so contextvar-backed lookups work in the worker.
        from hachi.core.obs.trace import bind as _bind_trace

        try:
            with _bind_trace(_trace_ctx) if _trace_ctx is not None else contextlib.nullcontext():
                try:
                    denied = self._ask_before_guard.check_tool(tool_call)
                    if denied is not None:
                        return (denied, True, None)
                    with span("tool.call", tool=tool_call.name):
                        result = self.registry.execute(tool_call)
                    return (result, False, None)
                except SuspendWorkflow as exc:
                    return (None, False, exc)
                except Exception as exc:
                    # Only the stringified message goes back to the model (it needs
                    # a compact error to reason about), but the original exception
                    # + traceback must not vanish. Log it with exc_info so the
                    # chain survives for debugging.
                    logger.error(
                        "Tool %s raised during execution: %s",
                        tool_call.name,
                        exc,
                        exc_info=exc,
                    )
                    return (f"Tool Execution Error: {str(exc)}", True, None)
        finally:
            detach_otel_context(otel_token)

    def add_user_message(self, text: str) -> Message:
        """Add a user query to the active session history, and return the message added."""
        message = Message(role="user", content=text)
        self.memory.add_message(message)
        return message

    def _build_system_prompt(self) -> str:
        """Construct the full system prompt from the base prompt and the task ledger header.

        If a TurnContext is active, uses the composed system_prompt from it.
        Otherwise, falls back to base_system_prompt + context_header.
        """
        if self._current_turn_context:
            # Use the frozen system prompt from the TurnContext
            # (already includes time header, memory snapshot, recall, and base prompt)
            return self._current_turn_context.system_prompt

        # Fallback for compatibility: build from base_system_prompt + task ledger.
        # get_context_header() is a legacy helper not in the ConversationMemory Protocol;
        # guard with getattr so minimal backends (tests, sub-agents) remain unaffected.
        _get_header = getattr(self.memory, "get_context_header", None)
        context_header = _get_header() if callable(_get_header) else ""
        if context_header:
            return f"{self.base_system_prompt}\n\n{context_header}"
        return self.base_system_prompt

    def _system_blocks(self) -> tuple[str, str | None]:
        """Return ``(cacheable prefix, per-turn tail)`` for the system prompt.

        Uses the frozen TurnContext's precomputed cache-aware split when present
        so the stable brain/.og prefix carries the cache breakpoint and the
        volatile time/recall tail stays after it. Falls back to the full prompt as
        a single (cacheable) block when there is no split.
        """
        tc = self._current_turn_context
        if tc is not None and tc.cacheable_system:
            return tc.cacheable_system, (tc.dynamic_system or None)
        return self._build_system_prompt(), None

    def _maybe_apply_routing_snapshot(self) -> None:
        """Pull a newer routing snapshot from the store if one is available.

        Called at the start of each turn boundary (inside ``_resolve_turn_client``
        or directly from ``run()`` when ``router`` is ``None``).  Safe to call
        from any single-session thread. No lock is needed because each router is
        per-session and is only accessed from that session's own turn thread.

        No-op when:
          - ``routing_store`` is ``None`` (hot-reload not configured).
          - ``router`` is ``None`` (no router to update).
          - The store version equals the last-applied version (already current).
          - The store has no snapshot yet (``current_snapshot is None``).
        """
        if self.routing_store is None or self.router is None:
            return
        store_version = self.routing_store.version
        if store_version <= self._applied_routing_version:
            return
        snap = self.routing_store.current_snapshot
        if snap is None:
            return
        self.router.apply_snapshot(snap)
        self._applied_routing_version = store_version

    def _resolve_turn_client(self, user_input: str) -> None:
        """Classify *user_input* and resolve a capability-tiered client via the router.

        Sets :attr:`_turn_client` for this turn.  Falls back to :attr:`llm_client`
        if the router raises (e.g. :class:`~hachi.core.llm.NoRouteError`
        or any unexpected error) so the turn always completes.

        Called at the start of :meth:`run` only when :attr:`router` is not ``None``.
        """
        from hachi.core.llm import NoRouteError, classify_turn_capability

        # Pull a newer routing snapshot before this turn's select() calls.
        self._maybe_apply_routing_snapshot()

        # Reset the sticky cache so this turn re-selects independently.
        self.router.new_turn()

        capability = classify_turn_capability(user_input)
        try:
            resolved = self.router.select(capability)
            self._turn_client = resolved.client
            logger.debug(
                "hot-path routing: capability=%s primary=%s",
                capability,
                resolved.descriptor.id,
            )
        except NoRouteError as exc:
            # A router falling back to the default client changes which model
            # serves this turn, so log at WARNING, not DEBUG, to keep it
            # visible in normal operation.
            logger.warning(
                "hot-path routing: no route for capability=%s; falling back to llm_client (%s): %s",
                capability,
                getattr(self.llm_client, "model", "unknown"),
                exc,
            )
            self._turn_client = self.llm_client
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "hot-path routing: unexpected error for capability=%s; falling back to "
                "llm_client (%s): %s",
                capability,
                getattr(self.llm_client, "model", "unknown"),
                exc,
            )
            self._turn_client = self.llm_client

    def cancel(self) -> None:
        """Stop the turn within about a second, also while it waits for the model.

        Thread-safe. The reply keeps the text that had arrived, and the history stays
        well-formed (all tool_use blocks have matching tool_result blocks). A tool that
        is running isn't interrupted, but the turn no longer waits for it.

        Two waits last longer: a new connection to the model's server, up to 10 seconds,
        and the call that summarizes a long conversation.
        """
        self._cancel_event.set()

    def shutdown(self, wait: bool = True) -> None:
        """Shut down the internal thread pool. Call on session close."""
        self._tool_pool.shutdown(wait=wait)

    def _stream_generate(self, on_delta: Callable[[str], None], **kwargs: Any) -> LLMResponse:
        """Drive generate_stream(), emit per-chunk callbacks, return the LLMResponse.

        Retries on pre-stream transient errors, after the wait that ``plan_retry``
        gives. Does NOT retry mid-stream failures to avoid emitting duplicate output.

        Checks the cancel flag and wall-clock deadline after each chunk so an
        in-flight generation can be interrupted promptly by cancel() or a timeout.
        Raises ``_StreamCancelled`` or ``_StreamTimedOut`` (both internal-only;
        caught immediately in ``run()``) when interrupted mid-stream so the caller
        can commit partial text and return a clean result without touching LLMResponse.
        """
        delay = waited = 0.0
        for attempt in itertools.count(1):
            chunks_yielded = 0
            streamed_parts: list[str] = []
            sent: dict[str, Any] = {}
            try:
                pause(delay)
                sent = kwargs
                gen = stream_well_formed(self._turn_client, **kwargs)
                while True:
                    try:
                        chunk = next(gen)
                    except StopIteration as si:
                        return si.value
                    chunks_yielded += 1
                    streamed_parts.append(chunk)
                    on_delta(chunk)
                    # Cooperative mid-stream cancel: check after each chunk so an
                    # in-flight generation stops as soon as the next chunk arrives.
                    self._raise_if_over(streamed_parts, sent)
            except (_StreamCancelled, _StreamTimedOut):
                raise  # propagate to run() without retry
            except Exception as exc:
                self._raise_if_over(streamed_parts, sent, exc)
                wait = plan_retry(exc, attempt, _LLM_RETRY_BASE_DELAY, waited)
                if chunks_yielded > 0 or wait is None or not may_pass(exc):
                    raise
                delay, waited = wait, waited + wait
                logger.warning(
                    "LLM stream failed pre-output (attempt %d): %s; retrying in %.1fs",
                    attempt,
                    exc,
                    delay,
                )
                self.on_event(LLM_RETRY, describe_retry(exc, attempt, delay))
        return LLMResponse()  # unreachable; satisfies type checker

    def _raise_if_over(
        self, arrived: list[str], sent: dict[str, Any], cause: Exception | None = None
    ) -> None:
        """End a model call with the text that has *arrived* after a Stop or the time limit.

        A sub-agent's call also ends with the turn of the agent that started it. What the call
        used is estimated from the request that was *sent*, if any.
        """
        is_stopped = self._cancel_event.is_set() or stop_requested()
        if not (is_stopped or self._time_is_up() or isinstance(cause, ModelCallStoppedError)):
            return
        text = "".join(arrived)
        _spend_guard.record_cut_call(self.cost_tracker, self._turn_client, sent, text)
        raise (_StreamCancelled(text) if is_stopped else _StreamTimedOut(text)) from cause

    def _time_is_up(self) -> bool:
        return self._wall_deadline is not None and time.monotonic() >= self._wall_deadline

    def _keep_unfinished(self, unfinished: str, note: str) -> str:
        """Add the text of an *unfinished* step to the history, and return the whole turn's text.

        Without it, the model doesn't know what a later "continue" means (BB-553). The *note*
        is added in any case, because a user's message can't follow another one (BB-565).
        """
        block = {"type": "text", "text": f"{unfinished}\n\n{note}".lstrip()}
        # The turn is over, so it must not call the model to shorten its history.
        self.memory.add_message(Message(role="assistant", content=[block]), may_shorten=False)
        return "".join(self._partial_text) + unfinished

    def _stop_at_cancel(self, task: str, unfinished: str = "") -> str:
        """End the turn that a person stopped, and return what it has."""
        partial = self._keep_unfinished(unfinished, _turn_outcome.STOPPED_HERE)
        self.on_event("session_cancelled", {"partial_text": partial, "status": "user_cancel"})
        self.memory.complete_task(task, f"Cancelled: {partial[:80]}")
        return f"[CANCELLED] {partial}" if partial else "[CANCELLED]"

    def _stop_at_time_limit(self, task: str, unfinished: str = "") -> str:
        """End the turn, and return what it has, with the text of an *unfinished* step."""
        partial = self._keep_unfinished(unfinished, _turn_outcome.OUT_OF_TIME_HERE)
        ending = {"elapsed_s": self.max_wall_seconds, "partial_text": partial}
        self.on_event(SESSION_TIME_LIMIT, {**ending, "status": "time_limit"})
        self.memory.complete_task(task, f"Partial (time limit): {partial[:80]}")
        return (
            f"[TIME LIMIT REACHED] Turn exceeded {self.max_wall_seconds:.0f}s "
            f"wall-clock limit.{' Partial: ' + partial if partial else ''}"
        )

    def _end_cut_call(self, cut: _StreamCancelled | _StreamTimedOut, task: str) -> str | None:
        """End the turn whose call was *cut* short, or return None if the step can be repeated.

        A cap without room for another try cuts a call short too (BB-676). If nothing has arrived
        by then, a person can let the turn go on.
        """
        if isinstance(cut, _StreamCancelled):
            return self._stop_at_cancel(task, cut.partial_text)
        if (refusal := self._calls.take_refusal()) is None:
            return self._stop_at_time_limit(task, cut.partial_text)
        if not cut.partial_text:
            refusal = self._ask_before_guard.ask_to_go_on(self, refusal)
        return self._stop_at_cap(refusal, task, cut.partial_text) if refusal else None

    def _stop_before_tools(self, response: LLMResponse, task: str) -> str | None:
        """End the turn if its budget or its time doesn't allow the tools that *response* asks for.

        A finished answer is already paid for, so it is never held back (BB-1348). An answer that
        the model declined to finish ends the turn too (BB-650).
        """
        if declined := _turn_outcome.declined_reply(response):
            return declined
        if not response.tool_calls:
            return None
        if reason := self._turn_budget_exceeded():
            return self._stop_at_cap(_spend_guard.Refusal(reason), task, response.content or "")
        if self._time_is_up():
            return self._stop_at_time_limit(task, response.content or "")
        return None

    def _finish_task(self, response: LLMResponse, task: str) -> str:
        """Log the finished task, and return the answer, with a note if it isn't whole.

        The history keeps the model's raw text (BB-114).
        """
        answer = response.content or ""
        self.memory.complete_task(task, answer)
        if note := unfinished_note(response):
            logger.warning("Final answer isn't whole (stop_reason=%s)", response.stop_reason)
            self.on_event("text_delta", {"text": note})  # BB-374
        return _turn_outcome.quote_markers(answer) + note

    def _budget_exceeded(self) -> str | None:
        """Return a reason string if a per-session budget cap is hit, else None."""
        return _spend_guard.reached_cap_reason(self._session_caps())

    def _session_caps(self) -> tuple[_spend_guard.Cap, ...]:
        return _spend_guard.session_caps(self.cost_tracker, self.max_tokens, self.max_cost_usd)

    def _turn_caps(self) -> tuple[_spend_guard.Cap, ...]:
        return _spend_guard.turn_caps(
            self.cost_tracker,
            (self.max_tokens_per_turn, self._ask_before_guard.cost_cap(self.max_cost_per_turn)),
            (self._turn_tokens_start, self._turn_cost_start),
        )

    def _all_caps(self) -> tuple[_spend_guard.Cap, ...]:
        tracker, budget = self.cost_tracker, _spend_guard.scope_of(self.cost_tracker).daily_budget
        daily_caps = _spend_guard.daily_caps(tracker, budget)
        return (*self._session_caps(), *self._turn_caps(), *daily_caps)

    def _refuse_every_call(self) -> _spend_guard.Refusal | None:
        """Return why no call may run at all, or None while the session has room for one."""
        if budget_reason := self._budget_exceeded():
            return _spend_guard.Refusal(budget_reason)
        ceiling_reason = self._safety_ceiling_exceeded()
        return _spend_guard.Refusal(ceiling_reason, "safety_ceiling") if ceiling_reason else None

    def _refuse_next_call(
        self, request: dict[str, Any], asked: LoggedRequest | None = None
    ) -> _spend_guard.Refusal | None:
        """Return why *request* must not be sent, or None when it fits under every cap.

        Args:
            request: The keyword arguments for the model client.
            asked: The request that is about to go out for it, if there is one already.
        """
        scope = _spend_guard.scope_of(self.cost_tracker)
        caps = self._all_caps()
        review = _spend_guard.review_call(self._turn_client, request, caps, scope, asked)
        if review.warning and scope.claim_warning(review.warning):
            logger.warning(review.warning)
            self.on_event(BUDGET_UNENFORCED, {"message": review.warning})
        return review.refusal

    def _stop_at_cap(
        self, refusal: _spend_guard.Refusal, user_input: str, unfinished: str = ""
    ) -> str:
        """End the turn at a spending limit, and return what it has, with an *unfinished* step.

        A Stop while a person is asked to go on ends it as any other Stop does.
        """
        if self._cancel_event.is_set() or stop_requested():
            return self._stop_at_cancel(user_input, unfinished)
        partial = self._keep_unfinished(unfinished, _turn_outcome.SPENDING_LIMIT_HERE)
        self.on_event(BUDGET_EXCEEDED, {"reason": refusal.reason, "status": refusal.status})
        self.memory.complete_task(user_input, f"Stopped: {refusal.reason}")
        return f"[BUDGET LIMIT REACHED] {refusal.reason}{' Partial: ' + partial if partial else ''}"

    def _safety_ceiling_exceeded(self) -> str | None:
        """Return a reason string if the hard token safety ceiling is hit, else None.

        The ceiling is always checked, whatever caps the user configured. It prevents true
        runaway token consumption when no other cap is active. The upcoming call counts with
        the most that it can write, so a call that *would* cross the ceiling is refused
        before it starts.
        """
        # 0 if the client doesn't expose a limit: then only what is already used counts.
        next_call = getattr(getattr(self, "_turn_client", None), "max_tokens", 0) or 0
        return _spend_guard.ceiling_reason(self.cost_tracker, next_call, self._TOKEN_SAFETY_CEILING)

    def _emit_budget_nudge(self) -> None:
        """Emit a one-time informational nudge when no spend budget is configured.

        The nudge fires at most once per ExecutionLoop instance so it is not
        repeated every turn.  It is informational only; the loop continues.
        """
        if self._nudge_emitted:
            return
        if self.max_cost_usd > 0 or self.max_tokens > 0:
            # A budget is set; no nudge needed.
            return
        self._nudge_emitted = True
        logger.info(
            "[hachi] No spend budget configured.  Consider setting max_cost_usd or "
            "max_tokens to guard against unexpected API costs."
        )
        self.on_event(
            "budget_nudge",
            {
                "message": (
                    "No spend budget is configured for this session.  "
                    "Set max_cost_usd or max_tokens to add a spend guardrail."
                )
            },
        )

    def _turn_budget_exceeded(self) -> str | None:
        """Return a reason string if a per-turn budget cap stops the turn, else None.

        Compares the current cumulative snapshot against the baseline recorded at
        the start of this ``run()`` call, so only the spend incurred by the current
        user message is counted, not earlier turns in the same session.
        """
        refusal = _spend_guard.judge_caps(self._turn_caps(), _spend_guard.reached_cap_reason)
        refusal = self._ask_before_guard.ask_to_go_on(self, refusal)
        return refusal.reason if refusal else None

    @property
    def last_tool_calls(self) -> list[str]:
        """Tool names invoked during the most recent ``run()``, in call order.

        Powers the per-turn ``interaction_log``. Returns an empty list before the
        first run. A copy, so callers can't mutate loop state.
        """
        return list(getattr(self, "_last_tool_calls", []))

    @property
    def last_suspend(self) -> "SuspendWorkflow | None":
        """The ``SuspendWorkflow`` if the most recent ``run()`` ended by suspension, else None.

        Lets the caller persist a durable WAITING run + arm the wait registry.
        Reset at the start of every ``run()``.
        """
        return getattr(self, "_last_suspend", None)

    def run(self, max_iterations: int = 15, turn_context: TurnContext | None = None) -> str:
        """Execute the autonomous loop until the model stops calling tools or hits the limit.

        Args:
            max_iterations: Safety threshold to prevent infinite tool-calling loops.
            turn_context: Optional immutable context for this turn.
                         If provided, uses the composed system_prompt from the context
                         instead of mutating base_system_prompt. Prevents shared state issues.

        Returns:
            The final textual response from the agent.
        """
        # Set the turn context for this execution (used by _build_system_prompt)
        prev_context = self._current_turn_context
        self._current_turn_context = turn_context

        # Capture the user query for complete_task() calls later in the turn.
        # TurnContext is the authoritative source when present; fall back to the
        # memory attribute for callers that don't supply a TurnContext (sub-agents,
        # tests, legacy code paths).
        if turn_context is not None:
            user_input_for_turn: str = turn_context.user_input
        else:
            user_input_for_turn = getattr(self.memory, "_last_user_query", "")

        # Hot-path model tiering (see DECISIONS.md): classify the turn and resolve a
        # (possibly tiered) client via the router.
        # Runs once per turn; sticky-per-turn caching inside ModelRouter means subsequent
        # select() calls for the same capability within this turn hit the cache.
        # When router is None, _turn_client stays as llm_client (byte-for-byte back-compat).
        self._turn_client = self.llm_client
        if self.router is not None:
            self._resolve_turn_client(user_input_for_turn)

        # Only "core" tools are sent until the model unlocks groups this turn.
        # BB-32: seed with persistent groups (e.g. "mcp") so MCP tools are
        # always visible to the LLM without an explicit use_tools call.
        self._active_groups = set(self._persistent_groups)
        # Reset per-run state.
        self._cancel_event.clear()
        self._partial_text = []
        # Per-turn tool-call record (names, in call order) for the interaction_log.
        self._last_tool_calls: list[str] = []
        # Set when this run() ends by suspension, so the caller (AgentSession) can persist
        # a durable WAITING run + arm the wait registry. None on a normal turn.
        self._last_suspend: SuspendWorkflow | None = None
        self._ask_before_guard.reset_turn()

        # Wall-clock deadline for this run() call (None when disabled).
        # Set before anything else so the streaming helper can read it.
        if self.max_wall_seconds > 0:
            self._wall_deadline: float | None = time.monotonic() + self.max_wall_seconds
        else:
            self._wall_deadline = None

        # One-time nudge when no spend budget is configured.
        self._emit_budget_nudge()

        # Record the cost/token baseline at turn start so the per-turn caps count only
        # this turn.
        if self.cost_tracker is not None:
            _snap = _spend_guard.start_turn(self.cost_tracker, turn_context)
            self._turn_tokens_start = _snap.total_tokens
            self._turn_cost_start = _snap.estimated_cost_usd

        # Honor max_iterations declared on the TurnContext (overrides the default).
        if turn_context is not None:
            tc_max = getattr(turn_context, "max_iterations", None)
            if tc_max is not None:
                max_iterations = tc_max

        try:
            iterations = 0
            _tool_guard = _safety_guards.TurnToolGuard.for_loop(self)
            room = AnswerRoom()

            while iterations < max_iterations:
                iterations += 1

                # Cooperative cancel: check before each LLM call so a cancel()
                # call from another thread stops the loop at the iteration boundary
                # without leaving orphaned tool_use blocks in history.
                # A cancel() during the call ends it in _stream_generate.
                if self._cancel_event.is_set() or stop_requested():
                    return self._stop_at_cancel(user_input_for_turn)

                # Wall-clock deadline check at iteration boundary (belt-and-suspenders;
                # also checked inside the stream loop for faster response).
                if self._time_is_up():
                    return self._stop_at_time_limit(user_input_for_turn)

                # Stop before spending more if a per-session budget cap or the always-on
                # token safety ceiling was hit. This comes before compaction, which can
                # call the model to summarize the messages it drops.
                refusal = self._refuse_every_call()
                if refusal:
                    return self._stop_at_cap(refusal, user_input_for_turn)

                # Apply compaction, clearing, and repair, all behind the memory seam.
                iter_state = self.memory.prepare_for_turn()
                if iter_state.compacted:
                    self.on_event(
                        "compaction",
                        {"old_skill": iter_state.old_skill, "new_skill": self.memory.active_skill},
                    )
                if iter_state.tool_results_cleared:
                    self.on_event(
                        "tool_results_cleared", {"count": iter_state.tool_results_cleared}
                    )
                if iter_state.history_repaired:
                    self.on_event(
                        "history_repaired", {"orphaned_tool_uses": iter_state.history_repaired}
                    )

                # Repair any orphaned tool_use blocks before sending to the API.
                # Edge cases (mid-loop errors, compaction races) can leave tool_use
                # blocks without a matching tool_result, causing Anthropic 400s.
                _repair = getattr(self.memory, "repair_tool_pairs", None)
                if callable(_repair):
                    fixed = _repair()
                    if fixed:
                        self.on_event("history_repaired", {"orphaned_tool_uses": fixed})

                # Pre-generation context trim: if history is still large after the
                # standard housekeeping, do an extra tool-result sweep with aggressive
                # settings (smaller keep window, lower min_chars) before the LLM call so
                # fewer tokens are sent to the provider.  Guard with getattr: SubAgentMemory
                # is a lightweight stand-in that skips all compaction housekeeping.
                _estimate_fn = getattr(self.memory, "estimate_token_count", None)
                _clear_fn = getattr(self.memory, "clear_stale_tool_results", None)
                if callable(_estimate_fn) and callable(_clear_fn):
                    _pre_gen_tokens = _estimate_fn()
                    _scale = getattr(self.memory, "scale_to_budget", int)
                    if _pre_gen_tokens > _scale(_PRE_GEN_TRIM_THRESHOLD):
                        _extra_cleared = _clear_fn(keep_recent_messages=3, min_chars=200)
                        if _extra_cleared:
                            self.on_event(
                                "context_trimmed",
                                {"cleared": _extra_cleared, "tokens_before": _pre_gen_tokens},
                            )

                # Build the system prompt split into a stable cacheable prefix and a
                # per-turn tail, so prompt caching reads the brain/.og prefix instead
                # of rewriting it every turn (time/recall live in the dynamic tail).
                cacheable_system, dynamic_system = self._system_blocks()
                gen_kwargs: dict[str, Any] = {
                    "messages": self.memory.history,
                    "system_prompt": cacheable_system,
                    "tools": self.registry.get_schemas(self._active_groups),
                }
                # Only pass the dynamic block when there is one, so clients without
                # the cache-split parameter keep working unchanged.
                if dynamic_system is not None:
                    gen_kwargs["dynamic_system"] = dynamic_system
                room.add_note(gen_kwargs)

                # BB-1348: refuse a call that could cross a cap while it is still free.
                refusal = self._ask_before_guard.ask_to_go_on(
                    self, self._refuse_next_call(gen_kwargs)
                )
                if refusal:
                    return self._stop_at_cap(refusal, user_input_for_turn)

                self.on_event("thinking", {"iteration": iterations})

                # 1. Ask the LLM to generate the next step (streaming; emits text_delta
                #    events per chunk so TUI / SSE surfaces can render incrementally).
                delta_parts: list[str] = []

                def _on_delta(chunk: str, _parts: list[str] = delta_parts) -> None:
                    _parts.append(chunk)
                    self.on_event("text_delta", {"text": chunk})

                try:
                    _llm_model = getattr(self._turn_client, "model", "unknown")
                    with (
                        span("llm.generate", model=_llm_model),
                        stoppable_by(self._cancel_event, ends_at=self._wall_deadline),
                    ):
                        response = self._calls.ask(self._stream_generate, _on_delta, **gen_kwargs)
                        if response is None:
                            # Defense in depth: a resilient/streaming provider path can
                            # complete with a None value instead of raising when the
                            # upstream call fails (commonly: out of API credits, invalid
                            # key, or model unavailable). Surface a clear, logged error
                            # instead of crashing below on `response.usage` with an opaque
                            # AttributeError that masks the real cause.
                            raise RuntimeError(
                                "LLM returned no response: the AI provider call failed "
                                "(check API credits, key, and model configuration)."
                            )
                        # Enrich the span with token/cost telemetry while still inside
                        # the span context so attributes land on the correct span.
                        from hachi.core.obs.tracing import add_span_attributes

                        # ``usage`` can be absent on a degraded/empty provider response
                        # (e.g. a swallowed upstream failure); guard so telemetry never
                        # crashes the turn with an opaque AttributeError.
                        if response.usage is not None:
                            add_span_attributes(
                                llm_input_tokens=response.usage.input_tokens,
                                llm_output_tokens=response.usage.output_tokens,
                                llm_cache_read_tokens=response.usage.cache_read_tokens,
                                llm_cache_creation_tokens=response.usage.cache_creation_tokens,
                                llm_model=_llm_model,
                            )
                except (_StreamCancelled, _StreamTimedOut) as cut:
                    if (ended := self._end_cut_call(cut, user_input_for_turn)) is not None:
                        return ended
                    continue

                # Account for token usage / estimated cost and surface it live.
                if self.cost_tracker is not None:
                    # The history names it too, because a list or a fallback can choose it (BB-568).
                    self.answered_by = response.model or getattr(self._turn_client, "model", "")
                    self.cost_tracker.record(self.answered_by, response.usage, feature="chat")
                    self.on_event("usage", self.cost_tracker.snapshot().to_dict())
                    # Per-call cache/cost breakdown (hit-rate + fresh/cached/no-cache
                    # spread) so cache effectiveness is observable per request as well
                    # as in the aggregate. Guarded: observability never breaks a turn.
                    try:
                        self.on_event(
                            "cache_metrics",
                            self.cost_tracker.cache_metrics(self.answered_by, response.usage),
                        )
                    except Exception:
                        pass

                stopped = self._stop_before_tools(response, user_input_for_turn)
                if stopped is not None:
                    return stopped

                # Record the assistant's generation in history
                assistant_content: list[dict[str, Any]] = []

                if response.content:
                    assistant_content.append({"type": "text", "text": response.content})
                    # Emit the full text as a single text_chunk ONLY when streaming
                    # produced no incremental deltas (a non-streaming client/fallback).
                    # Delta listeners (TUI transcript, gateway SSE) accumulate
                    # text.stream.delta events; emitting BOTH the per-chunk deltas and
                    # the full chunk made them render the reply twice, with the full
                    # chunk appended on top of the text already built from the deltas.
                    if not delta_parts:
                        self.on_event("text_chunk", {"text": response.content})
                    self._partial_text.append(response.content)

                for tc in response.tool_calls:
                    assistant_content.append(tool_use_history_block(tc))

                if not assistant_content:
                    if iterations < max_iterations and room.allows_another_try(response):
                        continue
                    # Empty response with no tool calls means the LLM stopped
                    # cleanly (e.g. max_tokens reached mid-token). Treat it as a
                    # graceful finish rather than falling through to the misleading
                    # "exceeded maximum iterations" error.
                    return self._finish_task(response, user_input_for_turn)

                self.memory.add_message(Message(role="assistant", content=assistant_content))

                # 2. If no tools were called, the agent has finished its task
                if not response.tool_calls:
                    return self._finish_task(response, user_input_for_turn)

                # 3. Execute requested tools and detect skill switches
                # Pre-pass: apply control-flow side effects for all calls before
                # dispatching to the thread pool.  use_tools/load_skill mutate shared state
                # (active_groups, active_skill) that downstream tools may rely on, so they
                # must run before any tool is submitted.
                tool_results: list[dict[str, Any]] = []
                suspend_exc: SuspendWorkflow | None = None

                for tool_call in response.tool_calls:
                    self.on_event("tool_call", {"name": tool_call.name, "input": tool_call.input})
                    # Record for the per-turn interaction_log (sequential pre-pass, safe
                    # before the thread-pool dispatch below).
                    self._last_tool_calls.append(tool_call.name)

                    # Lazy tool loading: the model unlocks an optional group for the
                    # rest of this turn. The handler only confirms; state lives here.
                    if tool_call.name == "use_tools":
                        group = tool_call.input.get("group", "")
                        if group:
                            self._active_groups.add(group)

                    # Detect skill switch via load_skill calls (compaction deferred to next
                    # iteration)
                    if tool_call.name == "load_skill":
                        new_skill = tool_call.input.get("name", "")
                        if new_skill:
                            # Auto-unlock the skill's own tool group (its REST APIs are
                            # registered under group == skill name) so the model rarely
                            # needs an explicit use_tools call after loading a skill.
                            self._active_groups.add(new_skill)
                            # Track skill usage.
                            if self.skill_engine:
                                self.skill_engine.record_use(new_skill)
                            if new_skill != self.memory.active_skill:
                                self.memory.signal_skill_switch(new_skill)

                # Submit the tool calls to the thread pool (see submit_batch).
                # Results are collected in original order so the API receives a
                # well-ordered tool_result block list (Anthropic requires it).
                #
                # OTel context propagation: the OTel context and TraceContext are
                # captured HERE (on the turn thread, inside the agent.turn root
                # span) and forwarded into each worker so tool.call spans are
                # children of agent.turn across the thread boundary.  Without this
                # capture the pool workers start with a fresh empty context and
                # spans cannot be correlated.
                from hachi.core.obs.trace import current as _current_trace_ctx

                _otel_ctx = copy_otel_context()
                _trace_ctx = _current_trace_ctx()
                _tool_guard.wall_deadline = self._wall_deadline
                _futures = _tool_guard.submit_batch(
                    self._tool_pool,
                    self._execute_single_tool,
                    response.tool_calls,
                    _otel_ctx,
                    _trace_ctx,
                )

                # BB-115: most calls are already running, so a suspend must not
                # relabel calls that really ran as "[not executed]" (the model would
                # redo side effects on resume). On the first suspend, cancel() every
                # later call: True means it never started; anything else ran (or is
                # running) and is collected below with its REAL result.
                _never_ran: set[str] = set()
                for tool_call in response.tool_calls:
                    if tool_call.id in _never_ran:
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_call.id,
                                "content": "[not executed: workflow suspended]",
                            }
                        )
                        continue
                    raw_result, tool_error, _suspend = _tool_guard.await_result(
                        _futures[tool_call.id]
                    )
                    if _suspend is not None:
                        if suspend_exc is None:
                            suspend_exc = _suspend  # the first suspend is the one returned
                            _seen = False
                            for _later in response.tool_calls:
                                if _later.id == tool_call.id:
                                    _seen = True
                                elif _seen and _futures[_later.id].cancel():
                                    _never_ran.add(_later.id)
                        # The suspending call ran; it IS the suspend.
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_call.id,
                                "content": f"[workflow suspended: {_suspend.reason}]",
                            }
                        )
                        continue

                    # Most tools return text (stringified here). A tool that needs
                    # the model to *see* richer content (e.g. an image) returns a
                    # ToolResultBlocks, whose blocks pass through to the tool_result
                    # content untouched. Only this exact type opts into pass-through,
                    # so tools that return plain dicts keep being stringified.
                    if isinstance(raw_result, ToolResultBlocks):
                        result_content: Any = repair_json(list(raw_result.blocks))
                        result_summary = repair_text(raw_result.summary) or "[multimodal content]"
                    else:
                        result_content = _compress_tool_output(repair_text(str(raw_result)))
                        result_summary = result_content

                    self.on_event(
                        "tool_result",
                        {
                            "name": tool_call.name,
                            "result": result_summary[:TOOL_RESULT_PREVIEW_MAX],
                        },
                    )

                    tr: dict[str, Any] = {
                        "type": "tool_result",
                        "tool_use_id": tool_call.id,
                        "content": result_content,
                    }
                    if tool_error:
                        tr["is_error"] = True  # Signal failure to the Anthropic API
                    tool_results.append(tr)

                # Every tool_use block in the assistant message MUST have a matching
                # tool_result, or the next turn's history is rejected by the Anthropic
                # API (400). Safety net: synthesize a result for any call not answered above.
                answered_ids = {tr["tool_use_id"] for tr in tool_results}
                for tool_call in response.tool_calls:
                    if tool_call.id not in answered_ids:
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_call.id,
                                "content": "[not executed: workflow suspended]",
                            }
                        )

                if tool_results:
                    self.memory.add_message(Message(role="user", content=tool_results))

                if suspend_exc is not None:
                    self.memory.complete_task(
                        user_input_for_turn, f"Suspended: {suspend_exc.reason}"
                    )
                    # Surface the structured wait condition to the caller so the gateway
                    # can persist RunState(WAITING) + arm the registry. Without this
                    # the wait_kind/wait_key were lost inside the return string.
                    self._last_suspend = suspend_exc
                    return f"[WORKFLOW SUSPENDED] {' '.join(suspend_exc.reason.split())}"

            self.on_event(
                SESSION_ITERATION_LIMIT,
                {"iterations": max_iterations, "status": "incomplete"},
            )
            self.memory.complete_task(
                user_input_for_turn,
                f"Partial: iteration limit reached ({max_iterations})",
            )
            return (
                f"{INCOMPLETE_RESULT_PREFIX} The task reached the {max_iterations}-iteration "
                "limit and could not be fully completed. Reply 'continue' to pick up where "
                "it left off."
            )

        finally:
            # Restore previous context
            self._current_turn_context = prev_context
