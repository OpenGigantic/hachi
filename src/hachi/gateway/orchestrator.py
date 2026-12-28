"""The gateway orchestrator.

Binds the LLM client, workspace, skill engine, memory manager, integration runtime,
MCP servers, and all tools into a cohesive agent session.

Memory architecture:
    - Session Snapshot: User profile + workspace facts refreshed per turn.
    - Async Prefetch: Background recall starts during the previous turn.
    - Auto-Sync: Facts extracted after every completed turn (via the agent/_loop.py hook).

Runtime correctness:
    - Immutable TurnContext per turn (no mutation of shared loop state)
    - Durable job queue for background work (replaces daemon threads)
"""

import contextlib
import importlib.util
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hachi.core.agent import (
    ExecutionLoop,
    ToolRegistry,
    TurnContext,
    TurnOutcome,
    build_stable_base,
    cap_session_client,
    cap_title_client,
    read_ending,
    turn_outcome,
    without_declined,
)
from hachi.core.config import (
    DEFAULT_MODEL,
    ProviderSettings,
    ResolvedConfig,
    get_hachi_paths,
    permissions_in_force,
    resolve_enforced_caps,
    write_missing_permissions,
)
from hachi.core.events import (
    BOOT_COMPLETE,
    BOOT_PROGRESS,
    BUDGET_EXCEEDED,
    MCP_SERVER_FAILED,
    MCP_SERVER_READY,
    MCP_SERVER_STARTING,
    MCP_SHUTDOWN,
    SESSION_BUSY,
    SESSION_CHAT_COMPLETED,
    SESSION_CHAT_STARTED,
    SESSION_PERSISTED,
    SESSION_RESUMED,
    SESSION_SHUTDOWN,
    JobFailureSnapshot,
    JobSnapshot,
    MCPInventorySnapshot,
    MCPServerSnapshot,
    MemoryRecallSnapshot,
    PermissionAuditSnapshot,
    RuntimeEvent,
    RuntimeEventSnapshot,
    RuntimeReadModelStore,
    SessionStateSnapshot,
    SkillSnapshot,
    SubAgentReportSnapshot,
    TaskLedgerItemSnapshot,
    ToolCallSnapshot,
    adapt_event,
    now_iso,
)
from hachi.core.llm import (
    CLIENT_ERRORS,
    BaseLLMClient,
    Capability,
    CostTracker,
    DailyBudget,
    Message,
    SavedPrices,
    UnconfiguredLLMClient,
    clamp_nonnegative_cost_delta,
    create_llm_client,
    explain_address_mistake,
    identify_provider,
    record_last_spend,
    record_session_spend,
    repair_text,
    save_each_call,
    session_background_client,
    small_model,
    stoppable_by,
    today_utc_str,
)
from hachi.core.mcp import MCPManager, MCPServerConfig
from hachi.core.memory import (
    MemoryManager,
    MemoryProvider,
    MemorySources,
    add_episodes,
    message_texts,
    recall_for_message,
    render_recall,
    save_missing_episodes,
    save_session_episode,
    separate_questions,
    watch_memory,
)
from hachi.core.obs.trace import TraceContext
from hachi.core.obs.trace import bind as _bind_trace_ctx
from hachi.core.obs.tracing import configure_from_env, span
from hachi.core.runtime.cancellation import is_task_canceled
from hachi.core.runtime.forgetting import forget_conversations, open_stores
from hachi.core.runtime.state import ScheduledRun
from hachi.core.security import (
    APPROVAL_TIMEOUT_SECONDS,
    ActionApprover,
    AskBeforePolicy,
    CredentialVault,
    PermissionDecision,
    PermissionGate,
    PermissionRequest,
    SecretStore,
    ToolAccess,
    build_session_permissions,
    create_default_secret_store,
    turn_approvals,
)
from hachi.core.sessions import SessionStore, generate_title
from hachi.core.storage import CheckpointManager
from hachi.gateway._running_turns import report_failure, start_turn
from hachi.gateway._session_conversation import open_conversation
from hachi.gateway._turn_log import FinishedTurn, is_kept, log_turn, note_unsaved
from hachi.gateway._turn_totals import read_totals
from hachi.gateway._waiting_runs import note_turn
from hachi.gateway.job_registry import build_job_registry
from hachi.gateway.mcp_boot import ServerStart, reconcile_mcp_servers, start_side_by_side
from hachi.gateway.run_wakes import save_wait
from hachi.gateway.schedule_runs import run_in_chat
from hachi.gateway.shared_services import (
    ProcessSharedServices,
    open_run_state_store,
    resolve_session_store,
    shutdown_session_resources,
)
from hachi.gateway.skill_library import list_skills, reload_tool_servers
from hachi.gateway.turn_endings import ending_fields
from hachi.gateway.turn_rewind import TurnLog, TurnRewindMixin
from hachi.gateway.turns import TurnRequest, new_turn_id
from hachi.gateway.workspace import (
    get_skills_dir,
    get_workspace_dir,
    install_optional_skill_pack,
    load_brain,
    load_config,
)
from hachi.integrations.registry import NATIVE_INTEGRATIONS, ServicesFactory
from hachi.integrations.rest_adapter import UniversalRestAdapter
from hachi.integrations.result_labels import register_labeled_tools
from hachi.integrations.runtime import IntegrationRuntime
from hachi.integrations.service import IntegrationService
from hachi.jobs import (
    Job,
    JobQueue,
    JobRegistry,
    JobStatus,
    JobWorker,
    ResidentWorkerThread,
)
from hachi.jobs.scheduler import Scheduler, ScheduleRunner, ScheduleStore
from hachi.og_engine.engine import SkillEngine
from hachi.tools.catalog import TOOL_SPECS
from hachi.tools.google_tools import GOOGLE_TOOL_NAMES
from hachi.tools.registration import (
    BootDeps,
    ToolRegistrar,
)
from hachi.tools.search_tools import register_search_tools_for

logger = logging.getLogger(__name__)

# A stopped turn that is still connecting to its model ends after up to 10 seconds.
LAST_TURN_SECONDS = 12.0
# How many saved messages an agent looks at when it carries on a conversation. A model's
# context window has room for fewer, and the list of the others doesn't get longer.
_MOST_LOADED = 1_000


@dataclass(slots=True)
class CapabilityDescriptor:
    """One capability, such as an integration, and whether it is ready to use."""

    id: str
    kind: str
    enabled: bool
    configured: bool
    available: bool
    requires_scopes: tuple[str, ...]
    setup_hint: str
    factory: ServicesFactory | None = None


class CapabilityRegistry:
    """Capability state and lazy runtime instantiation for optional components."""

    def __init__(self, descriptors: Iterable[CapabilityDescriptor]):
        self._descriptors: dict[str, CapabilityDescriptor] = {item.id: item for item in descriptors}
        self._instances: dict[str, tuple[IntegrationService, ...]] = {}

    def iter_enabled(self) -> tuple[CapabilityDescriptor, ...]:
        return tuple(item for item in self._descriptors.values() if item.enabled)

    def get(self, capability_id: str) -> CapabilityDescriptor | None:
        return self._descriptors.get(capability_id)

    def status_snapshot(self) -> dict[str, dict[str, Any]]:
        return {
            item.id: {
                "kind": item.kind,
                "enabled": item.enabled,
                "configured": item.configured,
                "available": item.available,
                "requires_scopes": list(item.requires_scopes),
                "setup_hint": item.setup_hint,
            }
            for item in self._descriptors.values()
        }

    def instantiate(
        self, capability_id: str, approver: ActionApprover | None = None
    ) -> tuple[IntegrationService, ...]:
        if capability_id in self._instances:
            return self._instances[capability_id]

        descriptor = self._descriptors.get(capability_id)
        if not descriptor:
            raise KeyError(f"Unknown capability: {capability_id}")
        if not descriptor.enabled:
            raise RuntimeError(f"Capability '{capability_id}' is disabled")
        if not descriptor.available:
            raise RuntimeError(f"Capability '{capability_id}' is not available on this system")
        if not descriptor.configured:
            raise RuntimeError(f"Capability '{capability_id}' is not configured")
        if descriptor.factory is None:
            raise RuntimeError(f"Capability '{capability_id}' has no runtime factory")

        instance = descriptor.factory(approver)
        self._instances[capability_id] = instance
        return instance


def _is_module_available(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


# --- Lazy tool-loading taxonomy ------------------------------------------
# Curated "core" tools sent to the model on every turn. Everything else is
# lazily unlocked via use_tools(group) / load_skill (see ToolRegistry.classify).
_CORE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        # filesystem / shell
        "read_file",
        "find_files",
        "query_file",
        "write_file",
        "edit_file",
        "run_terminal_command",
        "rollback_changes",
        # ObjectGraph skills (3-pass) + the lazy-loading meta-tool. The skill-routing
        # contract in brain.og requires skill_dependencies / check_skill_assertions to
        # be present right after load_skill, so they stay core. The rarer authoring
        # tools (save_skill, skill_changelog) are lazy under the "authoring" group.
        "search_skills",
        "list_skills",
        "peek_skill",
        "load_skill",
        "skill_dependencies",
        "check_skill_assertions",
        "use_tools",
        # long-term memory / sessions
        "core_save_memory",
        "core_search_memory",
        "core_delete_memory",
        "core_save_user_profile",
        "core_search_user_profile",
        "core_delete_user_profile",
        "core_search_sessions",
        # delegation: delegate_task / list_roles are lazy under the "delegation" group.
        # web (the common case; richer browser actions are gated under "browser")
        "browse_web",
        # BB-33: search tools are always-on when a provider is configured;
        # they're only registered when Tavily (or another SearchProvider) is
        # present, so they cannot appear without a key. classify() must still
        # not reclassify them to "integrations" (which is never activated).
        "web_search",
        "extract_url",
    }
)

# Non-core, statically-known tools → their on-demand group. Per-skill REST tools
# are tagged at registration (group == skill name) and are not listed here.
_GROUP_BY_TOOL_NAME: dict[str, str] = {
    # Flagship-but-occasional tools trimmed out of always-on core to cut the per-turn
    # tool-schema footprint (~1.3K tokens). Discoverable via the system prompt's
    # "OPTIONAL TOOL GROUPS" list; the model unlocks them with use_tools(group=...).
    "delegate_task": "delegation",
    "delegate_parallel_tasks": "delegation",
    "list_roles": "delegation",
    "save_skill": "authoring",
    "skill_changelog": "authoring",
    "skill_traverse_hints": "authoring",
    "core_save_user_profile_structured": "memory",
    "list_mcp_servers": "mcp_servers",
    "add_mcp_server": "mcp_servers",
    "remove_mcp_server": "mcp_servers",
    "get_agent_config": "settings",
    "set_agent_config": "settings",
    "run_shell_script": "shell",
    "browser_act": "browser",
    "browser_screenshot": "browser",
    "python_sandbox": "sandbox",
    "create_schedule": "schedule",
    "schedule_task": "schedule",
    "list_schedules": "schedule",
    "delete_schedule": "schedule",
    "cancel_schedule": "schedule",
    "core_suspend_workflow": "workflow",
    "send_slack_message": "messaging",
    "send_discord_message": "messaging",
    "send_whatsapp_message": "messaging",
    "send_telegram_message": "messaging",
    "notify_user": "notifications",
    "send_email_digest": "notifications",
    "buffer_notification": "notifications",
    "flush_notification_digest": "notifications",
    "view_image": "vision",
    "transcribe_audio": "voice",
    "transcribe_and_summarize": "voice",
    "speak_text": "voice",
    "play_audio": "voice",
    "get_audio_info": "voice",
    **{name: "google" for name in GOOGLE_TOOL_NAMES},
}


def _coerce_float(*candidates: Any) -> float:
    """Return the first parseable float among candidates (config, then env), else 0.0."""
    for value in candidates:
        if value in (None, ""):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return 0.0


def _coerce_int(*candidates: Any) -> int:
    """Return the first parseable int among candidates (config, then env), else 0."""
    for value in candidates:
        if value in (None, ""):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return 0


def _build_capability_registry(config: dict[str, Any]) -> CapabilityRegistry:
    caps_cfg = config.get("capabilities", {})

    def cap_flags(cap_id: str) -> tuple[bool, bool]:
        payload = caps_cfg.get(cap_id, {}) if isinstance(caps_cfg, dict) else {}
        if not isinstance(payload, dict):
            return False, False
        enabled = bool(payload.get("enabled", False))
        # BB-11: if the config flag is off but the user already connected via the web UI
        # (token stored under "oauth2.<cap_id>"), treat the capability as enabled so
        # tools are registered without requiring a manual config edit or re-auth.
        if not enabled:
            try:
                from hachi.integrations.oauth_flow import OAuthTokenStore

                enabled = OAuthTokenStore().is_connected(cap_id)
            except Exception:
                pass
        return enabled, bool(payload.get("configured", False))

    descriptors = []
    for integration in NATIVE_INTEGRATIONS:
        enabled, configured = cap_flags(integration.id)
        descriptors.append(
            CapabilityDescriptor(
                id=integration.id,
                kind="native_integration",
                enabled=enabled,
                configured=configured,
                available=_is_module_available(integration.module),
                requires_scopes=integration.requires_scopes,
                setup_hint=integration.setup_hint,
                factory=integration.services,
            )
        )
    return CapabilityRegistry(descriptors)


def _register_capability_setup_stub(
    tool_registry: ToolRegistry, descriptor: CapabilityDescriptor
) -> None:
    # prose: off
    schema = {
        "name": f"setup_{descriptor.id}_capability",
        "description": (
            f"Explain how to finish setup for the optional {descriptor.id} capability."
        ),
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
        },
    }

    def _handler() -> str:
        state_bits = []
        if not descriptor.available:
            state_bits.append("integration SDK is not installed")
        if not descriptor.configured:
            state_bits.append("credentials/scopes are not configured")
        state = "; ".join(state_bits) if state_bits else "capability is disabled"
        return f"{descriptor.id} capability is unavailable: {state}. {descriptor.setup_hint}"

    # prose: on
    tool_registry.register(schema, _handler)


class AgentSession(TurnRewindMixin):
    """A persistent session wrapping the execution loop.

    Memory architecture:
            - Session Snapshot: User profile + top workspace facts refreshed each
                turn so newly saved profile facts are visible on the next response.
    - Async Prefetch: After each turn, a background thread pre-fetches context
      relevant to the user's latest message. The result is consumed at the START
      of the next turn, so the turn does not wait on recall.
    - Auto-Sync: After every turn, a background job looks for lasting facts in what the
      user typed.
    """

    # The memory backend: it searches, and builds each turn's long-term memory block.
    _memory_provider: MemoryProvider | None = None
    surface: str = "cli"  # Where the session's messages are typed.
    _ending_since: float | None = None  # When the session was first told to end.
    scheduled_run: ScheduledRun | None = None  # The run of a schedule that it does.

    def __init__(
        self,
        loop: ExecutionLoop,
        skill_engine: SkillEngine,
        memory: MemoryManager,
        integrations: IntegrationRuntime,
        mcp_manager: MCPManager,
        permission_gate: Any,
        model_name: str,
        event_emitter: Callable[[str, dict[str, Any]], None] | None = None,
        read_models: RuntimeReadModelStore | None = None,
        job_queue: JobQueue | None = None,
    ):
        self.loop = loop
        self.skill_engine = skill_engine
        self.memory = memory
        memory.extracts_each_turn = False  # This session does it, for what the user typed.
        self.integrations = integrations
        self.mcp_manager = mcp_manager
        self.permission_gate = permission_gate
        self.action_approver: ActionApprover | None = None  # Set by boot_agent.
        self.model_name = model_name
        self._original_system_prompt = loop.base_system_prompt
        self._event_emitter = event_emitter or (lambda *_a, **_kw: None)
        self._read_models = read_models or RuntimeReadModelStore()
        self._job_queue = job_queue
        self._job_worker = (
            JobWorker(job_queue, on_job_event=self._emit_event) if job_queue else None
        )
        # Set by boot_agent when a SQLiteJobQueue + ResidentWorkerThread are active.
        self._resident_worker: ResidentWorkerThread | None = None

        # Per-session turn serialization: prevents concurrent chat() calls from
        # corrupting interleaved user/assistant/tool-pair message history.
        self._chat_lock = threading.Lock()
        self._is_ending = threading.Event()
        self._turn_log = TurnLog()

        # Session snapshot (rebuilt each turn to keep profile updates visible)
        self._memory_snapshot: str | None = None
        self._memory_block = ""  # What the snapshot says, without its heading.

        # Queue-backed prefetch pipeline, keyed by turn_id to avoid cross-turn
        # races where a stale prefetch from turn N is consumed by turn N+1.
        self._prefetch_results: dict = {}  # turn_id -> List[dict]
        self._last_prefetch_turn_id: str | None = None  # turn_id most recently enqueued
        self._prefetch_lock = threading.Lock()

        # Session persistence
        self._session_store: SessionStore | None = None
        self._session_id: str | None = None
        self._run: int | None = None
        self._release_conversation: Callable[[], None] | None = None
        self.surface = "cli"  # Where the session's messages are typed.
        # Auto-title is generated once, from the first turn's exchange.
        self._title_generated: bool = False
        # Tracks the cumulative cost after the previous turn so we can compute the
        # per-turn delta for the daily spend ledger (CostTracker is cumulative).
        self._last_recorded_cost_usd: float = 0.0
        self.before_first_turn: Callable[[], None] | None = None
        # Same idea for tokens, so the interaction_log records a per-turn token count.
        self._last_recorded_tokens: int = 0

        # Rolling calendar-day spend cap.  Set by boot_agent from [limits] config /
        # HACHI_MAX_DAILY_COST_USD env.  None means unlimited (the default; fails open).
        self._max_daily_cost_usd: float | None = None

        # Resume support: prior-session turns replayed for TUI transcript rendering.
        # (role, content) pairs, oldest first; empty unless booted with resume.
        self._resumed_transcript: list[tuple[str, str]] = []
        self._resumed_from: str | None = None

        # Scheduler reference, set by boot_agent.
        self._scheduler: Any = None
        self._shared_services: ProcessSharedServices | None = None

        # When True, _enqueue_title_job uses handler_name= instead of
        # func= so the job survives a restart.  Set by boot_agent when
        # [jobs] durable_handlers=true.
        self._durable_title: bool = False

        # M1: number of past-session episodes to inject per turn (0 = disabled).
        # Set by boot_agent from memory settings (episodic_top_k).
        self._episodic_top_k: int = 3

        # Stage-C graph expansion: when True, each turn appends a concise graph-expanded
        # memory section to the recall block.  Set by boot_agent from memory.graph_recall.
        self._graph_recall: bool = True

        # BB-11: stashed by boot_agent so reload_search_provider() can rebuild the
        # ProviderRegistry with fresh credentials without a full restart.
        self._provider_registry: Any = None
        self._secret_store: Any = None

    @property
    def resumed_transcript(self) -> list[tuple[str, str]]:
        """User/assistant turns carried over from a resumed session (oldest first)."""
        return list(self._resumed_transcript)

    def _emit_event(self, event_name: str, payload: dict[str, Any] | None = None) -> None:
        self._event_emitter(event_name, payload or {})

    def set_memory_provider(self, provider: MemoryProvider | None) -> None:
        """Use *provider* for recall and for each turn's memory block."""
        self._memory_provider = provider

    def reload_search_provider(self) -> bool:
        """Re-evaluate search-provider availability after a credential change (BB-11).

        Rebuilds the :class:`~hachi.core.providers.registry.ProviderRegistry` with
        the current process environment (which now includes the newly stored key),
        then registers or updates ``web_search`` / ``extract_url`` on the live tool
        registry.  Returns *True* when a provider is now active, *False* when no
        search key is available yet.

        Must only be called after ``boot_agent`` has stashed ``_secret_store`` on
        this session.  No-op (returns *False*) when the store is not yet attached.
        """
        if self._secret_store is None:
            return False
        try:
            from hachi.core.config import load_effective_config
            from hachi.core.providers.registry import ProviderRegistry

            cfg = load_effective_config()
            self._provider_registry = ProviderRegistry.from_config(cfg, self._secret_store)
            from hachi.gateway.shared_services import ProcessSharedServices

            shared = ProcessSharedServices.instance()
            if shared is not None:
                shared.provider_registry = self._provider_registry
            provider = self._provider_registry.get_search()
            if provider is None:
                return False
            register_search_tools_for(provider, self.loop.registry, self.permission_gate)
            return True
        except Exception:
            logger.debug("reload_search_provider: failed", exc_info=True)
            return False

    def set_session_store(self, store: SessionStore, model: str = "unknown"):
        """Bind a SessionStore and start a new persistent session.

        Args:
            store: The SQLite-backed session store.
            model: The LLM model name for this session's metadata.
        """
        self._session_store = store
        self._session_id = store.start_session(model=model)

    def resume_from_session(
        self, source_session_id: str, max_messages: int | None = None, turns: Sequence[str] = ()
    ) -> int:
        """Replay a prior session's transcript into active memory (full context reload).

        The bound SessionStore must already be set. The MemoryManager gets as much of the
        prior user/assistant turns as an open chat keeps, so the next LLM call sees the
        earlier conversation. They are cached as ``resumed_transcript`` for the UI to render.
        Tool rows are skipped; only the visible dialogue is restored.

        Args:
            source_session_id: The session whose transcript to load.
            max_messages: Cap on how many recent messages to carry over, or None to let
                the size of the model's context window decide.
            turns: The turns to load, or none to load the newest ones.

        Returns:
            The number of messages seeded into memory.
        """
        if not self._session_store:
            return 0

        rows = (
            self._session_store.turns.names.read_turns(source_session_id, turns)
            if turns
            else self._session_store.get_session_messages(
                source_session_id, max_messages or _MOST_LOADED, opening=0 if max_messages else 2
            )
        )
        seeded: list[Message] = []
        transcript: list[tuple[str, str]] = []
        for row in rows:
            role = str(row.get("role", ""))
            content = row.get("content") or ""
            if role not in {"user", "assistant"} or not content:
                continue
            seeded.append(Message(role=role, content=content))
            transcript.append((role, content))

        self._resumed_transcript, self._resumed_from = transcript, source_session_id
        return self.memory.restore_conversation(separate_questions(without_declined(seeded)))

    # ==========================================
    # TUI Read-Model Snapshots
    # ==========================================

    def snapshot_session_state(self) -> SessionStateSnapshot:
        """Immutable summary of current session state for UI inspection."""
        tracker = getattr(self.loop, "cost_tracker", None)
        cost = tracker.snapshot() if tracker is not None else None
        return SessionStateSnapshot(
            session_id=self._session_id or "",
            active_skill=self.memory.active_skill,
            last_user_query=getattr(self.memory, "_last_user_query", ""),
            model_name=self.model_name,
            boot_ready=self._read_models.boot_ready(),
            pending_job_count=len(self._read_models.active_jobs()),
            total_tokens=cost.total_tokens if cost else 0,
            estimated_cost_usd=round(cost.estimated_cost_usd, 6) if cost else 0.0,
        )

    def snapshot_usage(self) -> dict[str, Any]:
        """Detailed token/cost breakdown for the Ops dashboard.

        Exposes the full CostSnapshot (input/output/cache-read/cache-creation/total
        tokens, call_count, estimated_cost_usd). Empty dict before the first LLM call.
        """
        tracker = getattr(self.loop, "cost_tracker", None)
        return tracker.snapshot().to_dict() if tracker is not None else {}

    def snapshot_task_ledger(self, limit: int = 50) -> tuple[TaskLedgerItemSnapshot, ...]:
        """Immutable task ledger records for timeline views."""
        records = self.memory.task_ledger[-limit:]
        return tuple(
            TaskLedgerItemSnapshot(
                skill_name=record.skill_name,
                user_query=record.user_query,
                summary=record.summary,
            )
            for record in records
        )

    def snapshot_skills(self, limit: int = 100) -> tuple[SkillSnapshot, ...]:
        """Immutable inventory of loaded .og skills with usage stats.

        Shows the ObjectGraph skill inventory in the TUI: which skills are loaded, how
        often each has been used, and when. Sorted by use_count desc (most-used
        first) by the engine.
        """
        return list_skills(self.skill_engine, limit)

    def snapshot_gardener_diffs(self) -> list[dict]:
        """Return pending memory-diff proposals from the last gardener run.

        Reads the pending_diffs.json file written by MemoryGardener.run().
        Returns an empty list if the file is missing or unreadable.
        """
        from hachi.core.memory import GardeningResult

        memory_dir = getattr(self.memory, "memory_dir", None)
        if memory_dir is None:
            return []
        diffs_path = memory_dir / GardeningResult._PENDING_DIFFS_FILE
        result = GardeningResult.load(diffs_path)
        from dataclasses import asdict

        return [asdict(p) for p in result.pending_review]

    def snapshot_og_explorer(self) -> dict:
        """Return data for the OG Explorer TUI screen.

        Includes the full skill inventory with usage stats plus pass-depth
        counters so the explorer can show token-efficiency metrics.
        """
        inventory = self.skill_engine.get_skill_inventory()
        counters = self.skill_engine.get_usage_counters()
        node_count = len(self.skill_engine.get_all_nodes())
        return {
            "skills": inventory,
            "counters": counters,
            "node_count": node_count,
        }

    def list_provider_models(self) -> list[str]:
        """Return model ids from the registry when available, else from live discovery.

        Tries the :class:`~hachi.core.llm.ModelRegistry` first
        (populated from bundled defaults + provider discovery at boot).  Falls back
        to a live ``list_models()`` call when no registry is wired in.
        """
        # Registry-backed path.
        router = getattr(self.loop, "router", None)
        if router is not None:
            try:
                registry = getattr(router, "_registry", None)
                if registry is not None:
                    return [d.id for d in registry.all()]
            except Exception:
                logger.debug("list_provider_models: registry path failed", exc_info=True)

        # Fallback: live discovery via the client (pre-routing path).
        client = getattr(self.loop, "llm_client", None)
        lister = getattr(client, "list_models", None)
        if not callable(lister):
            return []
        try:
            return list(lister())
        except Exception:
            logger.warning("Failed to list provider models", exc_info=True)
            return []

    def query_recent_sessions(self, limit: int = 10) -> tuple[dict[str, Any], ...]:
        """Recent persisted sessions from SessionStore."""
        if not self._session_store:
            return tuple()
        return tuple(self._session_store.get_recent_sessions(limit=limit))

    def query_session_messages(
        self, session_id: str, limit: int = 500
    ) -> tuple[dict[str, Any], ...]:
        """Chronological transcript for a persisted session (resume/history replay)."""
        if not self._session_store:
            return tuple()
        return tuple(self._session_store.get_session_messages(session_id, limit=limit))

    def delete_session(self, session_id: str) -> bool:
        """Permanently delete a persisted session + its messages. True if it existed."""
        if not self._session_store:
            return False
        with open_stores(self._memory_provider) as stores:
            return bool(forget_conversations(stores, [session_id]))

    def set_session_owner(self, owner_token_hash: str) -> str | None:
        """Persist the bearer token hash owning this session and return its store ID."""
        if self._session_store and self._session_id:
            self._session_store.set_session_owner(self._session_id, owner_token_hash)
            return self._session_id
        return None

    def query_session_owner(self, session_id: str) -> str | None:
        """Return the persisted owner token hash for a session, or None."""
        if not self._session_store:
            return None
        return self._session_store.get_session_owner(session_id)

    @property
    def memory_provider(self) -> MemoryProvider | None:
        """The session's memory backend, which the gateway uses too."""
        return self._memory_provider

    def search_memory(self, query: str, top_k: int) -> list[dict[str, Any]]:
        """Search the session's memory provider (BB-138)."""
        if self._memory_provider is not None:
            return self._memory_provider.search(query, top_k=top_k)
        return []

    def query_memory_recall(self, query: str, top_k: int = 8) -> tuple[MemoryRecallSnapshot, ...]:
        """Immutable memory recall search snapshots."""
        rows = self.search_memory(query, top_k)
        return tuple(
            MemoryRecallSnapshot(
                fact_id=row.get("id", ""),
                content=row.get("raw_content") or row.get("content", ""),
                category=row.get("category", "workspace_state"),
                timestamp=row.get("timestamp", ""),
            )
            for row in rows
        )

    def snapshot_permission_audit(self, limit: int = 50) -> tuple[PermissionAuditSnapshot, ...]:
        """Recent permission request/decision audit entries."""
        return self._read_models.permission_audit(limit=limit)

    def run_schedule_now(self, schedule_id: str) -> bool:
        """Force-trigger a schedule immediately (Work screen "Run now").

        Runs the task in this chat (:func:`~hachi.gateway.schedule_runs.run_in_chat`),
        via the existing background job queue so the HTTP request returns without
        waiting for the agent turn to finish. This mirrors ``_enqueue_title_job``'s
        ``func=`` closure path (BB-36).

        Returns:
            ``True`` if the schedule id was found and the run was dispatched (in
            the background); ``False`` if no schedule matches ``schedule_id`` or
            the scheduler/runner is not wired up (never booted, or booted without
            proactive scheduling).
        """
        if self._scheduler is None:
            return False
        runner = getattr(self, "_schedule_runner", None)
        fire = getattr(runner, "_fire", None)
        if fire is None:
            return False
        schedule = self._scheduler.get(schedule_id)
        if schedule is None:
            return False

        def _run() -> None:
            self._scheduler.run_now(schedule.schedule_id, fire)

        if not self._job_queue:
            _run()
            return True

        job = Job(
            job_id="",
            name="schedule_run_now",
            status=JobStatus.PENDING,
            func=_run,
            job_type="background",
            session_id=self._session_id,
        )
        try:
            self._job_queue.enqueue(job)
        except Exception:
            # Log enqueue failures instead of swallowing them; fall back to inline.
            logger.warning(
                "run_schedule_now: job queue enqueue failed; running inline",
                exc_info=True,
            )
            _run()
        return True

    def snapshot_mcp_inventory(self) -> MCPInventorySnapshot:
        """Current MCP server and tool inventory."""
        inventory_rows = self.mcp_manager.get_inventory()
        servers = tuple(
            MCPServerSnapshot(
                name=row.get("name", "unknown"),
                status=row.get("status", "unknown"),
                tool_count=int(row.get("tool_count", 0)),
                tools=tuple(row.get("tools", [])),
                transport=row.get("transport", "stdio"),
                err=row.get("err"),
            )
            for row in inventory_rows
        )
        return MCPInventorySnapshot(
            server_count=len(servers),
            total_tool_count=sum(server.tool_count for server in servers),
            servers=servers,
        )

    def add_mcp_server_live(
        self,
        cfg: MCPServerConfig,
        registry: ToolRegistry,
        emit: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Connect a newly-registered MCP server without restarting the gateway.

        Persists and connects the server, then registers its tools in the live
        ToolRegistry so they are immediately available to the agent.

        Args:
            cfg:      The transport-aware config for the new server.
            registry: The live ToolRegistry to mount the new tools onto.
            emit:     Optional event emitter (same signature as the runtime emitter).

        Returns:
            A dict with ``ok``, ``tool_count``, and ``status``.
        """
        from hachi.core.events import (
            MCP_SERVER_FAILED,
            MCP_SERVER_READY,
            MCP_SERVER_STARTING,
        )

        _emit = emit or (lambda *_: None)
        _emit(MCP_SERVER_STARTING, {"server": cfg.name})
        # A server that is added again gets a new connection, so the old one ends.
        self.mcp_manager.unregister_server_tools(cfg.name, registry)
        try:
            started = self.mcp_manager.setup_from_config(cfg)
        except Exception as exc:
            logger.warning("[mcp] hot-reload of '%s' failed: %s", cfg.name, exc)
            _emit(MCP_SERVER_FAILED, {"server": cfg.name, "reason": str(exc)})
            return {"ok": False, "tool_count": 0, "status": "failed", "error": str(exc)}

        if not started:
            _emit(MCP_SERVER_FAILED, {"server": cfg.name, "reason": "startup failed"})
            return {"ok": False, "tool_count": 0, "status": "failed"}

        tool_count = self.mcp_manager.get_server_tool_count(cfg.name)
        # Register the new server's tools into the live tool registry
        server = self.mcp_manager._servers.get(cfg.name)
        if server is not None:
            self.mcp_manager._register_server_tools(
                cfg.name,
                server,
                registry,
                approver=getattr(self, "action_approver", None),
            )
        # BB-32: reclassify the new server's tools into "mcp" group and ensure
        # the group is always-on for the running loop so the LLM sees them
        # immediately without requiring a use_tools call.
        registry.reclassify_by_prefix({f"{cfg.name}_": "mcp"})
        self.loop._persistent_groups.add("mcp")
        _emit(MCP_SERVER_READY, {"server": cfg.name, "tool_count": tool_count})
        return {"ok": True, "tool_count": tool_count, "status": "ready"}

    def remove_mcp_server_live(self, name: str) -> dict[str, Any]:
        """Tear down a live MCP server without restarting the gateway.

        Stops the connection and unregisters its tools from the live
        ToolRegistry so it disappears from ``GET /runtime/mcp/inventory``
        immediately.  Used by the delete-server control-plane path.

        Args:
            name: The logical name of the server to remove.

        Returns:
            Dict with ``ok`` and ``removed_live`` (whether a live server existed).
        """
        removed = self.mcp_manager.remove_server(name, self.loop.registry)
        return {"ok": True, "name": name, "removed_live": removed}

    def set_mcp_tools_active(self, name: str, active: bool) -> dict[str, Any]:
        """Enable/disable a live MCP server's tools without a gateway restart.

        Disabling unregisters the server's tools from the live ToolRegistry (the
        connection and inventory entry remain, so it can be re-enabled). Enabling
        re-registers them.  When the server is not currently live (e.g. it was
        disabled in a prior session and skipped at boot), this is a no-op live and
        the change takes effect on the next session boot via the persisted flag.

        Args:
            name:   The logical name of the server.
            active: ``True`` to (re-)register tools, ``False`` to unregister them.

        Returns:
            Dict with ``ok``, ``name``, ``active``, and ``live`` (whether the
            server was present and the change was applied in-session).
        """
        if active:
            live = self.mcp_manager.register_server_tools(
                name,
                self.loop.registry,
                approver=getattr(self, "action_approver", None),
            )
        else:
            live = name in self.mcp_manager._servers
            self.mcp_manager.unregister_server_tools(name, self.loop.registry)
        return {"ok": True, "name": name, "active": active, "live": bool(live)}

    def snapshot_active_jobs(self) -> tuple[JobSnapshot, ...]:
        """Active background jobs (delegations and long-running runtime operations)."""
        return self._read_models.active_jobs()

    def snapshot_failed_jobs(self, limit: int = 20) -> tuple[JobFailureSnapshot, ...]:
        """Recently failed jobs for operator diagnostics."""
        return self._read_models.failed_jobs(limit=limit)

    def query_subagent_reports(
        self, query: str = "recent delegation", top_k: int = 10
    ) -> tuple[SubAgentReportSnapshot, ...]:
        """Sub-agent execution reports from the delegation log plus recent runtime events."""
        runtime_reports = list(self._read_models.subagent_reports(limit=top_k))
        if self._memory_provider is None:
            return tuple(runtime_reports)

        for delegation in self._memory_provider.search_delegations(query, top_k):
            runtime_reports.append(
                SubAgentReportSnapshot(
                    role=delegation.role,
                    status=delegation.status,
                    duration_seconds=delegation.duration_seconds,
                    iterations=delegation.iterations,
                    summary=delegation.text,
                )
            )

        return tuple(runtime_reports[-top_k:])

    def snapshot_tool_calls(self, limit: int = 50) -> tuple[ToolCallSnapshot, ...]:
        """Recent tool-call timeline (start→completion pairs with durations)."""
        return self._read_models.tool_calls(limit=limit)

    def snapshot_runtime_events(self, limit: int = 100) -> tuple[RuntimeEventSnapshot, ...]:
        """Recent normalized runtime events for operator diagnostics."""
        return self._read_models.runtime_events(limit=limit)

    def snapshot_events_since(
        self, after: int, limit: int = 100
    ) -> tuple[RuntimeEventSnapshot, ...]:
        """Sequenced events past ``after``; gateway polling reads only from here."""
        return self._read_models.read_events_since(after, limit=limit)

    def snapshot_memory_facts(self) -> dict:
        """Return grouped memory facts, blocked items, and proposed changes for the web UI.

        The session's memory provider lists the facts about the user, about Hachi,
        and about the workspace, and the writes the memory guard blocked.

        Returns:
            Dict with keys ``groups`` (list of fact groups), ``blocked`` (list of quarantined
            items), and ``proposed`` (always None; there is no moderation pipeline yet).
        """
        if self._memory_provider is None:
            return {"groups": [], "blocked": [], "proposed": None}
        listing = self._memory_provider.read_listing()
        groups = [
            {
                "id": group.id,
                "title": group.title,
                "facts": [{"id": f.id, "text": f.text, "source": f.source} for f in group.facts],
            }
            for group in listing.groups
        ]
        blocked = [{"id": b.id, "text": b.text, "reason": b.reason} for b in listing.blocked]
        # proposed: no moderation pipeline yet, so always null.
        return {"groups": groups, "blocked": blocked, "proposed": None}

    def snapshot_og_graph(self) -> dict:
        """Return ObjectGraph node graph for the OG Explorer web screen.

        Delegates to :func:`og_graph_from_engine` using this session's skill engine.

        Returns:
            Dict with key ``nodes`` containing a list of node dicts and ``count``
            with the number of nodes.
        """
        return og_graph_from_engine(self.skill_engine)

    # ==========================================
    # Session Memory Snapshot
    # ==========================================

    def _refresh_memory_block(self) -> str:
        """Update the memory block for the current chat turn, and return the facts that are new.

        Called at the start of each chat() call. The block has the user profile, the agent's
        directives, and the newest facts. It stays the same during a chat, unless one of them
        is forgotten or changed, so that the model's provider can read the chat from its cache.
        """
        if self._memory_provider is None:
            return ""
        kept = self._memory_block if self.memory.history else ""
        self._memory_block, added = self._memory_provider.continue_memory_snapshot(kept)
        body = self._memory_block
        # prose: off
        heading = "\n\n--- LONG-TERM MEMORY (frozen at session start) ---\n"
        self._memory_snapshot = f"{heading}{body}\n" if body else ""
        return f"\n\n--- LONG-TERM MEMORY (saved since) ---\n{added}" if added else ""
        # prose: on

    # ==========================================
    # Async Prefetch Pipeline
    # ==========================================

    def set_resident_worker(self, worker: ResidentWorkerThread) -> None:
        """Bind a ResidentWorkerThread started by boot_agent."""
        self._resident_worker = worker

    def _drain_job_queue(self) -> None:
        """Drain the queue synchronously as a fallback; no-op while the resident worker runs.

        A session that ends leaves its jobs in the queue for the next start (BB-583).
        """
        worker = self._resident_worker
        if worker and (worker.is_running or self._is_ending.is_set()):
            return
        if not self._job_worker:
            return
        while self._job_worker.execute_one():
            continue

    def _run_prefetch_job(self, query: str, turn_id: str = "compat") -> list[dict]:
        """Execute memory recall (facts + episodes) and store the result keyed by *turn_id*.

        Episodic recall runs here so it does not block the inline turn path on
        turns 2+.  Trade-off: episodic results use the *previous* turn's query,
        an accepted heuristic (see "Episodic recall offloaded from inline turn path"
        in docs/DECISIONS.md).
        """
        results: list[dict] = []
        if self._memory_provider is not None:
            try:
                results = self.search_memory(query, top_k=5)
            except Exception:
                # Log prefetch recall failures instead of swallowing them.
                logger.warning(
                    "_run_prefetch_job: memory search failed for query %r",
                    query[:80],
                    exc_info=True,
                )
                results = []

            results = add_episodes(results, self._memory_provider, query, self._episodic_top_k)

        with self._prefetch_lock:
            # Store under turn_id so _pop_prefetch can validate provenance
            self._prefetch_results[turn_id] = results

        return results

    def _enqueue_prefetch_job(self, query: str, turn_id: str) -> None:
        if not is_kept(self.surface):  # There is no next turn.
            return
        # Record the turn_id so _pop_prefetch can validate provenance
        with self._prefetch_lock:
            self._last_prefetch_turn_id = turn_id

        if not self._job_queue:
            self._run_prefetch_job(query, turn_id)
            return

        job = Job(
            job_id="",
            name="prefetch_recall",
            status=JobStatus.PENDING,
            func=self._run_prefetch_job,
            args=(query, turn_id),  # pass turn_id so the result is stored under it
            job_type="prefetch",
            session_id=self._session_id,
            turn_id=turn_id,
        )

        try:
            self._job_queue.enqueue(job)
        except Exception:
            # Log enqueue failures instead of swallowing them; fall back to inline.
            logger.warning(
                "_enqueue_prefetch_job: job queue enqueue failed; running prefetch inline",
                exc_info=True,
            )
            self._run_prefetch_job(query, turn_id)

    def _fire_prefetch(self, query: str) -> None:
        """Compatibility wrapper for the queue-backed prefetch pipeline."""
        self._enqueue_prefetch_job(query, turn_id="compat")  # legacy callers have no turn_id

    def _run_title_job(self, session_id: str, user_input: str, assistant_response: str) -> str:
        """Generate and persist a title for *session_id* from its first exchange.

        Best-effort: a model call produces the title, with a deterministic
        fallback baked into :func:`generate_title`. Persisting is guarded so a
        store hiccup never surfaces as a turn error.
        """
        if self._session_store:
            existing = self._session_store.get_session(session_id)
            if existing and existing.get("title"):
                return str(existing["title"])
        client = getattr(self, "_title_client", None) or getattr(self.loop, "llm_client", None)
        # Pass cost_tracker so title-generation tokens are counted in the session's
        # cumulative spend.  The ``cost_tracker`` kwarg on generate_title is optional;
        # the inspect guard means a titler without it never breaks title generation.
        _tracker = getattr(self.loop, "cost_tracker", None)
        try:
            import inspect as _inspect

            _sig = _inspect.signature(generate_title)
            if "cost_tracker" in _sig.parameters:
                title = generate_title(
                    user_input, assistant_response, llm_client=client, cost_tracker=_tracker
                )
            else:
                title = generate_title(user_input, assistant_response, llm_client=client)
        except Exception:
            title = generate_title(user_input, assistant_response, llm_client=client)
        if self._session_store:
            try:
                if _tracker is not None:
                    record_session_spend(_tracker, self._session_store, session_id)
                self._session_store.set_session_title(session_id, title)
            except Exception:
                # Log title persistence failures instead of swallowing them.
                logger.warning(
                    "_run_title_job: failed to persist session title for %s",
                    session_id,
                    exc_info=True,
                )
        return title

    def _enqueue_title_job(self, session_id: str, user_input: str, response: str) -> None:
        """Queue first-turn title generation, or run it inline if no queue exists.

        When ``_durable_title=True`` (set by boot_agent when
        ``[jobs] durable_handlers=true``), the job is enqueued with
        ``handler_name="generate_title"`` + serializable payload so it survives a
        process restart.  The durable path uses a deterministic fallback title
        (no LLM call); see ``handle_generate_title`` in runtime/job_handlers.py.

        When ``_durable_title=False`` (default), the ``func=`` path runs and
        produces an LLM-generated title.
        """
        if not is_kept(self.surface):
            return
        if not self._job_queue:
            self._run_title_job(session_id, user_input, response)
            return

        if self._durable_title:
            # Durable path: serializable payload, survives restart.
            job = Job(
                job_id="",
                name="session_title",
                status=JobStatus.PENDING,
                handler_name="generate_title",
                payload={
                    "session_id": session_id,
                    "user_message": user_input,
                    "assistant_message": response,
                },
                job_type="background",
                session_id=session_id,
            )
        else:
            # Default path: func= closure with LLM client access.
            job = Job(
                job_id="",
                name="session_title",
                status=JobStatus.PENDING,
                func=self._run_title_job,
                args=(session_id, user_input, response),
                job_type="background",
                session_id=session_id,
            )
        try:
            self._job_queue.enqueue(job)
        except Exception:
            # Log enqueue failures instead of swallowing them; fall back to inline.
            logger.warning(
                "_enqueue_title_job: job queue enqueue failed; running title generation inline",
                exc_info=True,
            )
            self._run_title_job(session_id, user_input, response)

    def _pop_prefetch(self) -> list[dict]:
        """Consume and delete the prefetched results for the last enqueued turn.

        Validates the turn_id before consuming so a stale result from a
        previous (or concurrent) turn is never served to the wrong turn.
        Returns an empty list if the result is not yet ready or there is no matching entry.
        """
        with self._prefetch_lock:
            tid = self._last_prefetch_turn_id
            if tid is None:
                return []
            results = self._prefetch_results.pop(tid, [])
            self._last_prefetch_turn_id = None
        return results

    # ==========================================
    # Chat Entry Point
    # ==========================================

    def chat(self, user_input: str, *, surface: str = "", turn: TurnRequest | None = None) -> str:
        """Send a message to the agent and trigger the autonomous loop.

        Architecture:
            - Serializes concurrent callers via a per-session lock so history is
              never corrupted by interleaved user/assistant/tool-pair messages.
            - Creates an immutable TurnContext per turn (no shared state mutation)
            - Passes the context to ExecutionLoop.run() for use during execution
            - Previous turns' prefetch results are consumed, not blocking

        Prompt composition (per TurnContext):
            1. Time header: changes every turn (not cached)
            2. Frozen snapshot: stable across all turns (prefix-cached)
            3. Recalled context: from async prefetch (turn-specific addendum)
            4. Original prompt: brain.og + skills + permissions (stable)

        Args:
            user_input: The user's message for this turn.
            surface: The originating surface for this request, e.g. "cli", "tui",
                     "web", "webhook", or "schedule". Defaults to the session's own.
                     It is recorded on the TurnContext and with the message.
            turn: The id to run the turn under, when the caller names it. Without
                  one, the turn gets a new id.

        Returns:
            The reply, always a string.
        """
        user_input = repair_text(user_input)
        # Emit session.busy when another turn is already running so UIs can show
        # queued state. The acquire() then blocks until the current turn finishes.
        if not self._chat_lock.acquire(blocking=False):
            self._emit_event(SESSION_BUSY, {"queued_input_preview": user_input[:80]})
            self._chat_lock.acquire()  # blocks until the current turn is done

        try:
            if self.before_first_turn is not None:
                self.before_first_turn()
            self._rewind_for(turn)
            with stoppable_by(self._is_ending):
                return self._chat_impl(user_input, surface=surface or self.surface, turn=turn)
        finally:
            self._chat_lock.release()

    @property
    def _answered_by(self) -> str:
        """The model of the last answer, or the default model before there is one."""
        return getattr(self.loop, "answered_by", "") or self.model_name

    def end_turns(self) -> None:
        """Stop the running turn and any later one, because the session is about to end.

        The turn is saved with what it has, most often within a second. No background job
        starts any more either. A signal handler can call this, because it takes no lock that
        the turn can hold.
        """
        if self._ending_since is None:
            self._ending_since = time.monotonic()
        self._is_ending.set()
        if self._resident_worker is not None:
            self._resident_worker.request_stop()

    def _wait_for_last_turn(self) -> None:
        """Let a turn that runs in another thread save what it has, before the store closes.

        The time counts from the request to end, so that sessions that end together share it.
        """
        begun = self._ending_since or time.monotonic()
        left = max(0.0, begun + LAST_TURN_SECONDS - time.monotonic())
        if self._chat_lock.acquire(timeout=left):
            self._chat_lock.release()
        else:
            logger.warning("shutdown: the last turn didn't end in time, so it isn't saved")

    def _chat_impl(self, user_input: str, *, surface: str, turn: TurnRequest | None) -> str:
        """Internal single-turn implementation; must only be called while _chat_lock is held."""
        # 1. Refresh memory snapshot at turn start
        turn_id = turn.turn_id if turn is not None else new_turn_id()

        # Build the TraceContext and open the agent.turn ROOT span.  All child spans
        # (llm.generate, tool.call) will nest under this root via OTel context
        # propagation (thread pool fix in agent/_loop.py).  The trace_id == turn_id per ADR-0005.
        _trace_ctx = TraceContext(
            trace_id=turn_id,
            session_id=self._session_id or "unknown",
            # SINGLE-TENANT: "session" is a hardcoded placeholder; account_id is intentionally
            # unplumbed, which is safe only under one-operator-per-install (see "Document the
            # single-tenant constraint" in docs/DECISIONS.md). Before supporting a 2nd
            # principal/tenant, plumb the authenticated principal → account_id into BOTH
            # the memory paths AND the ProcessSharedServices fingerprint (see SECURITY.md
            # "Trust model").
            principal="session",
            surface=surface,
        )

        with (
            _bind_trace_ctx(_trace_ctx),
            span(
                "agent.turn",
                turn_id=turn_id,
                session_id=self._session_id or "unknown",
                surface=surface,
            ),
            report_failure(self._emit_event, turn_id, lambda: read_totals(self.loop)),
        ):
            try:
                return self._chat_impl_inner(user_input, turn_id=turn_id, surface=surface)
            except BaseException:
                # The model calls before the error cost money too (BB-600).
                self._record_last_spend()
                raise

    def _write_interaction_log(
        self,
        *,
        turn_id: str,
        user_input: str,
        response: str,
        recalled: list[dict[str, Any]],
        turn_cost_usd: float,
        turn_tokens: int,
    ) -> None:
        """Append the per-turn ``interaction_log`` row (best-effort).

        Maps the live turn's in-scope values (recalled facts → ``memory_hits``, the loop's
        per-turn tool names, the active model, the per-turn cost/token deltas) onto one
        durable eval/audit row. A logging failure is swallowed: it must never break a turn.
        """
        if not (self._session_store and self._session_id and is_kept(self.surface)):
            return
        try:
            self._session_store.log_interaction(
                session_id=self._session_id,
                turn_id=turn_id,
                user_input=user_input,
                agent_output=response,
                tool_calls=getattr(self.loop, "last_tool_calls", []),
                memory_hits=[r.get("content", "") for r in (recalled or [])],
                model_used=self._answered_by or None,
                token_cost=turn_cost_usd,
                tokens=turn_tokens,
            )
        except Exception:
            logger.warning(
                "_chat_impl: failed to write interaction_log for turn %s", turn_id, exc_info=True
            )

    def _persist_suspended_run_if_any(self, *, turn_id: str, reply: str = "") -> str:
        """Save a durable WAITING run when the turn ended by ``core_suspend_workflow``.

        Without it, the loop's ``[WORKFLOW SUSPENDED]`` string would be the only trace, and
        nothing could wake, recover, or list the task.

        Returns:
            The reply of the turn, with what becomes of the task (BB-761).
        """
        note_turn(self, turn_id)
        suspend = getattr(self.loop, "last_suspend", None)
        if suspend is None or not self._session_id or not is_kept(self.surface):
            return reply
        if is_task_canceled():
            return "[CANCELLED]"  # The task can't begin to wait again (BB-771).
        return reply + save_wait(self, turn_id, suspend)

    def _daily_cap_exceeded(self) -> str | None:
        """Return a reason string if today's rolling spend cap is hit, else ``None``.

        Best-effort: if ``_session_store`` is absent or the read fails, returns ``None``
        so the turn always runs rather than crashing (safe fail-open).  The cap is only
        checked when ``_max_daily_cost_usd`` is set to a positive value.
        """
        if not self._max_daily_cost_usd:
            return None
        if self._session_store is None:
            return None
        try:
            # BB-56: key on UTC (matching the write side below), not the host's
            # local date; otherwise spend near midnight is misattributed to the
            # wrong day for any user not in UTC.
            today = today_utc_str()
            spent = self._session_store.get_daily_spend(today)
            if spent >= self._max_daily_cost_usd:
                return (
                    f"daily cost cap reached (~${spent:.4f} >= ${self._max_daily_cost_usd:.2f}). "
                    "Raise `limits.max_daily_cost_usd`, then start a new session."
                )
        except Exception:
            logger.warning(
                "_daily_cap_exceeded: failed to read daily spend; skipping cap check",
                exc_info=True,
            )
        return None

    def _chat_impl_inner(self, user_input: str, *, turn_id: str, surface: str) -> str:
        """Inner implementation body (runs inside the agent.turn root span)."""
        self._emit_event(
            SESSION_CHAT_STARTED,
            {
                "turn_id": turn_id,
                "session_id": self._session_id,
                "request_id": start_turn(turn_id),
                "user_input": user_input,
                "prompt_preview": user_input[:140],
                **read_totals(self.loop),
            },
        )

        self._drain_job_queue()

        # 1b. Enforce the rolling daily spend cap before spending any more tokens.
        #     Best-effort: a store read failure falls through (safe fail-open).
        daily_cap_reason = self._daily_cap_exceeded()
        if daily_cap_reason:
            self._emit_event(BUDGET_EXCEEDED, {"reason": daily_cap_reason})
            return self._complete_turn(turn_id, f"[BUDGET LIMIT REACHED] {daily_cap_reason}")

        new_facts = self._refresh_memory_block()

        # 2. Recall for this message. The previous turn's prefetch embeds new facts ahead of
        #    time, and its result stands in when the search for this message fails.
        turns = self._session_store.turns if self._session_store else None
        recalled = recall_for_message(
            user_input,
            MemorySources(self._memory_provider, turns, self._episodic_top_k, self._session_id),
            in_context=message_texts(self.memory.history),
            prefetched=self._pop_prefetch(),
        )

        # 3. Build the dynamic recall injection
        recall_block = render_recall(recalled)

        # 3b. Stage-C graph expansion: appends a graph-traversed section to recall_block.
        #     Additive only; never replaces the semantic/episodic floor.  Wrapped in a
        #     broad try/except so a graph failure never breaks a turn.
        if self._graph_recall:
            try:
                from hachi.core.config import get_hachi_paths
                from hachi.core.memory import build_graph_recall_section

                _graph_section = build_graph_recall_section(
                    user_input=user_input,
                    memory_dir=getattr(self.memory, "memory_dir", None)
                    or get_hachi_paths().memory_dir,
                    existing_recall=recall_block,
                    own_session=self._session_id,
                )
                if _graph_section:
                    recall_block += _graph_section
            except Exception:
                logger.debug(
                    "_chat_impl_inner: graph recall failed for turn %s (non-fatal)",
                    turn_id,
                    exc_info=True,
                )

        recall_block += new_facts

        # 4. Create immutable TurnContext
        # The turn's prompt lives here; loop.base_system_prompt is never mutated
        turn_context = TurnContext.build(
            turn_id=turn_id,
            session_id=self._session_id or "unknown",
            user_input=user_input,
            system_prompt_base=self._original_system_prompt,
            active_skill=self.memory.active_skill,
            user_profile_snapshot=self._memory_snapshot if self._memory_snapshot else None,
            recalled_context=recall_block if recall_block else None,
            surface=surface,  # derived from the caller's request surface
        )

        if self.mcp_manager.server_count:
            self.mcp_manager.follow_tool_changes(self.loop.registry)

        # 5. Add user message and run with TurnContext (no mutation)
        checkpoint = self.memory.capture_turn_checkpoint()
        user_message = self.loop.add_user_message(user_input)
        # loop.run() may return None (e.g. empty content path); normalize to str
        with turn_approvals(self.action_approver) as approvals, watch_memory() as changes:
            turn_context = replace(turn_context, approvals=approvals)
            response: str = self.loop.run(turn_context=turn_context) or ""
        if turn_outcome(response) is TurnOutcome.DECLINED:
            self.memory.drop_turn()  # Claude declines each request that still holds it.

        # 5b. If the loop suspended this turn, persist a durable WAITING run + arm its wait
        #     condition. This gives the wake/recover/sweep subsystem and
        #     GET /runs their inputs. No-op on a normal turn.
        response = self._persist_suspended_run_if_any(turn_id=turn_id, reply=response)

        # 6. Queue prefetch for the NEXT turn
        self._enqueue_prefetch_job(user_input, turn_id)

        # 7. Log messages to session store (non-critical, fire-and-forget)
        unsaved = ""
        if self._session_store and self._session_id:
            try:
                used = getattr(self.loop, "last_tool_calls", None)
                turn = FinishedTurn(
                    turn_id, user_input, response or "", surface, self._answered_by, used, changes
                )
                user_row_id = log_turn(
                    turn, self._session_store, self._session_id, self.memory, self._memory_provider
                )
                self._record_turn(turn_id, user_message, user_row_id, checkpoint)
                self._emit_event(
                    SESSION_PERSISTED,
                    {
                        "turn_id": turn_id,
                        "session_id": self._session_id,
                        "messages_written": 2 if is_kept(surface) else 0,
                    },
                )
            except Exception as exc:
                logger.warning(
                    "_chat_impl: failed to log turn %s to session store", turn_id, exc_info=True
                )
                unsaved = note_unsaved(surface, response, exc)
                self._emit_event("text_delta", {"text": unsaved})

            # Save the session's totals once more, with what a tool or a sub-agent spent
            # after the last call, and work out what this turn used.
            _turn_cost_usd = 0.0
            _turn_tokens = 0
            try:
                tracker = getattr(self.loop, "cost_tracker", None)
                if tracker is not None:
                    snap = record_session_spend(tracker, self._session_store, self._session_id)
                    # Compute the per-turn delta from the cumulative snapshot for the
                    # turn's row in the interaction log.
                    turn_delta = snap.estimated_cost_usd - self._last_recorded_cost_usd
                    self._last_recorded_cost_usd = snap.estimated_cost_usd
                    # BB-56: a negative delta (e.g. a cost_tracker reset mid-session)
                    # is clamped to 0.0 AND logged, never silently dropped, so a
                    # real anomaly stays visible.
                    _turn_cost_usd = clamp_nonnegative_cost_delta(
                        turn_delta, context=self._session_id or "unknown-session"
                    )
                    _turn_tokens = max(0, snap.total_tokens - self._last_recorded_tokens)
                    self._last_recorded_tokens = snap.total_tokens
            except Exception:
                # Log cost persistence failures instead of swallowing them.
                logger.warning(
                    "_chat_impl: failed to record session cost for %s",
                    self._session_id,
                    exc_info=True,
                )

            # 8. Append the per-turn interaction_log row: row-level eval/audit
            #    ground truth (rateable, mineable, auditable).
            self._write_interaction_log(
                turn_id=turn_id,
                user_input=user_input,
                response=response or "",
                # The id of a past message, not its text, which is deleted with its session.
                recalled=[
                    {"content": item.text if item.source == "fact" else item.id}
                    for item in recalled
                ],
                turn_cost_usd=_turn_cost_usd,
                turn_tokens=_turn_tokens,
            )

            # Generate a session title once, from the opening exchange. Runs on the
            # job queue so it never blocks this turn (drained at the next turn /
            # shutdown); falls back to inline generation when no queue is wired.
            # A turn that a cap stopped or the model declined has no exchange to title, and
            # the title costs a call.
            untitled = (TurnOutcome.SPENDING_LIMIT, TurnOutcome.DECLINED)
            if not (self._title_generated or turn_outcome(response) in untitled):
                self._title_generated = True
                if self._is_ending.is_set():  # Nobody waits for another call to the model.
                    self._session_store.set_session_title(
                        self._session_id, generate_title(user_input)
                    )
                else:
                    self._enqueue_title_job(self._session_id, user_input, response or "")

        return self._complete_turn(turn_id, response + unsaved)

    def _complete_turn(self, turn_id: str, response: str) -> str:
        """Report the end of a turn, and return its *response*."""
        self._emit_event(
            SESSION_CHAT_COMPLETED,
            {
                "turn_id": turn_id,
                "session_id": self._session_id,
                "response_preview": (response or "")[:180],
                **ending_fields(read_ending(response)),
                # C-MODEL: actual model id for the last turn (None before first turn), so the
                # frontend can show the last used model without a separate API call.
                "model": self._answered_by or None,
                **read_totals(self.loop),
            },
        )

        return response

    def _record_last_spend(self) -> None:
        """Save what the session spent since its last finished turn."""
        tracker = getattr(self.loop, "cost_tracker", None)
        record_last_spend(tracker, self._session_store, self._session_id)

    def _stop_schedule_runner(self) -> None:
        runner = getattr(self, "_schedule_runner", None)
        if runner is None:
            return
        runner.stop()
        shared = getattr(self, "_shared_services", None)
        if shared is not None:
            shared.release_schedule_runner(runner)

    def shutdown(self) -> None:
        """Stop the running turn, save the session, and close everything that it holds."""
        self.end_turns()
        self._wait_for_last_turn()
        self._stop_schedule_runner()

        if self._resident_worker:
            self._resident_worker.stop()
        else:
            self._drain_job_queue()

        # The memory provider keeps a digest of the session's turns for later sessions.
        if self._session_id and self._session_store and self._memory_provider is not None:
            try:
                save_session_episode(self._memory_provider, self._session_store, self._session_id)
            except Exception:
                logger.warning("shutdown: failed to capture episodic summary", exc_info=True)

        self._record_last_spend()
        queue = getattr(self, "_job_queue", None)
        if queue is not None and self._session_id:
            queue.discard_pending_func_jobs(self._session_id)
        # End persistent session, owned job queue, and owned MCP pool (skipping shared singletons).
        has_ended = shutdown_session_resources(
            self,
            emit_mcp_shutdown=lambda count: self._emit_event(MCP_SHUTDOWN, {"server_count": count}),
        )

        # Shut down the per-session tool-execution thread pool (ExecutionLoop
        # creates its own ThreadPoolExecutor per session; leaving it running
        # after session close leaks 4 worker threads per ended session).
        try:
            self.loop.shutdown(wait=False)
        except Exception:
            # Log tool-pool shutdown failures instead of swallowing them.
            logger.warning("shutdown: failed to shut down loop tool pool", exc_info=True)

        # Close LLM HTTP clients (OpenAICompatibleClient/ollama hold an httpx.Client;
        # AnthropicClient has no close(); the getattr guard makes both safe).
        for client in (
            getattr(self.loop, "llm_client", None),
            getattr(self, "_sub_agent_client", None),
            getattr(self, "_title_client", None),
            getattr(getattr(self, "memory", None), "_llm_client", None),
        ):
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    # Log client close failures instead of swallowing them.
                    logger.warning(
                        "shutdown: failed to close LLM client %r",
                        type(client).__name__,
                        exc_info=True,
                    )

        self._close_browser()
        self.integrations.shutdown()
        if has_ended:  # Another agent that carries it on writes to the same event log (BB-580).
            self._emit_event(
                SESSION_SHUTDOWN, {"session_id": self._session_id, "timestamp": now_iso()}
            )

    def _close_browser(self) -> None:
        """Shut down the browser worker thread and the headless browser if one was started."""
        browser = getattr(self, "_browser_controller", None)
        if browser is not None:
            try:
                browser.close()
            except Exception:
                # Log browser shutdown failures instead of swallowing them.
                logger.warning("shutdown: failed to close browser controller", exc_info=True)


# ==========================================
# MCP Dynamic Configuration
# ==========================================


def _node_is_community_pack(source_file: str, packs_root: str) -> bool:
    """True if an .og node was loaded from an installed community-pack dir.

    Community packs install under ``<skills_dir>/packs/``; bundled/built-in
    skills live elsewhere (inside the package).  Used to tier-gate untrusted,
    web-installable MCP servers.
    """
    if not source_file:
        return False
    try:
        src = os.path.realpath(source_file)
        root = os.path.realpath(packs_root)
        return os.path.commonpath([src, root]) == root
    except (ValueError, OSError):
        return False


def _configure_mcp_servers(
    skill_engine: SkillEngine,
    mcp_manager: MCPManager,
    gate: PermissionGate,
    emit: Callable[[str, dict[str, Any]], None],
    config: dict[str, Any] | None = None,
    definitions: dict[str, str] | None = None,
):
    """Start MCP servers with permissions-aware configuration.

    In addition to ``.og`` nodes with ``role=mcp``, also boots servers
    declared under ``[mcp_servers]`` in ``settings.toml`` so API-registered
    servers (written by ``POST /runtime/mcp/register``) survive a gateway restart.
    Duplicate names (declared in both sources) are de-duped: the ``.og`` definition
    takes precedence and the TOML entry is skipped.

    The filesystem MCP server's allowed directories are pulled dynamically from
    the PermissionGate instead of being hardcoded in mcp-services.og.
    Non-filesystem MCP servers (Gmail, Calendar, etc.) are started as-is.

    Args:
        skill_engine: The loaded skill engine containing MCP node definitions.
        mcp_manager: The MCP manager to start servers on.
        gate: The PermissionGate loaded from device-permissions.og.
        emit: Event emitter callback for boot-progress events.
        config: Optional raw config dict (the same dict returned by
            :func:`~hachi.gateway.workspace.load_config`).  When provided,
            ``config.get("mcp_servers", {})`` entries are parsed and started
            after the ``.og`` pass, subject to the same permission gate.
        definitions: Shared MCP server definitions keyed by server name.
    """
    packs_root = str(get_hachi_paths().skills_dir / "packs")

    # An ``enabled = false`` flag under ``[mcp_servers.NAME]`` in settings.toml acts
    # as a per-server kill switch / deletion tombstone (written by the disable and
    # delete control-plane paths). It is honored for BOTH .og-declared servers and
    # API-registered TOML servers so a disabled/deleted server does not silently come
    # back on the next gateway boot.
    _mcp_enabled_map: dict[str, bool] = {}
    if config is not None:
        _raw_for_enabled = config.get("mcp_servers")
        if isinstance(_raw_for_enabled, dict):
            for _sname, _sentry in _raw_for_enabled.items():
                if isinstance(_sentry, dict):
                    _mcp_enabled_map[str(_sname)] = bool(_sentry.get("enabled", True))

    # Track which server names were launched from .og nodes so TOML entries for
    # the same name are skipped (de-dup: .og wins).
    og_server_names: set[str] = set()
    starts: list[ServerStart] = []
    for node in skill_engine.get_nodes_by_role("mcp"):
        if not _mcp_enabled_map.get(node.name, True):
            logger.info("_configure_mcp_servers: skipping disabled MCP server %r", node.name)
            emit(MCP_SERVER_FAILED, {"server": node.name, "reason": "disabled by operator"})
            continue
        emit(MCP_SERVER_STARTING, {"server": node.name})
        if node.name == "filesystem_mcp":
            # Skip entirely if user disabled MCP filesystem
            if not gate.is_mcp_filesystem_enabled():
                emit(
                    MCP_SERVER_FAILED,
                    {
                        "server": node.name,
                        "reason": "filesystem MCP disabled by permissions",
                    },
                )
                continue

            # Override the hardcoded args with resolved paths from device-permissions.og
            allowed = gate.get_allowed_paths()
            if allowed:
                server = ("-y", "@modelcontextprotocol/server-filesystem")
                node.config["args"] = [*server, *(str(p) for p in allowed)]
        else:
            # A non-filesystem MCP server runs an arbitrary command at boot.
            # Community-pack-sourced and agent-authored servers must be tier-gated /
            # explicitly approved so unapproved code cannot execute on next launch.
            agent_authored = (node.config or {}).get("authored_by") == "agent"
            trusted = (
                not _node_is_community_pack(node.source_file, packs_root) and not agent_authored
            )
            decision = gate.is_mcp_server_allowed(node.name, trusted=trusted)
            if not decision.allowed:
                emit(
                    MCP_SERVER_FAILED,
                    {"server": node.name, "reason": decision.reason},
                )
                continue

        # Start the server (filesystem with dynamic paths, or other MCP servers unchanged)
        definition = repr(sorted((node.config or {}).items()))
        starts.append(
            ServerStart(node.name, partial(mcp_manager.setup_from_node, node), definition)
        )
        og_server_names.add(node.name)

    # Load TOML [mcp_servers] entries so servers registered via the API
    # (written to settings.toml by POST /runtime/mcp/register) survive a restart.
    toml_mcp_entries: dict[str, Any] = {}
    if config is not None:
        _raw = config.get("mcp_servers")
        if isinstance(_raw, dict):
            toml_mcp_entries = _raw

    for server_name, entry in toml_mcp_entries.items():
        if not isinstance(entry, dict):
            continue
        if not entry.get("enabled", True):
            # Disabled / deleted (tombstone): do not boot it.
            logger.info("_configure_mcp_servers: skipping disabled MCP server %r", server_name)
            continue
        if server_name in og_server_names:
            # .og definition takes precedence; skip the TOML duplicate.
            logger.debug(
                "_configure_mcp_servers: TOML entry %r skipped (already started from .og)",
                server_name,
            )
            continue
        emit(MCP_SERVER_STARTING, {"server": server_name})
        try:
            cfg = MCPServerConfig.from_toml_entry(server_name, entry)
        except Exception:
            _reason = "invalid TOML config"
            emit(MCP_SERVER_FAILED, {"server": server_name, "reason": _reason})
            mcp_manager.register_boot_failure(server_name, _reason)
            logger.warning(
                "_configure_mcp_servers: failed to parse TOML entry for %r",
                server_name,
                exc_info=True,
            )
            continue

        # TOML [mcp_servers] entries are USER-authored config (added by the user via the
        # UI/CLI or by editing settings.toml directly), so they are trusted by definition,
        # unlike community-pack .og servers (which are web-installed code and must be
        # tier-gated). Without trusted=True, a UI-registered server is silently DENIED under
        # the default "guided" tier and never appears in the conversation.
        decision = gate.is_mcp_server_allowed(server_name, trusted=True)
        if not decision.allowed:
            emit(MCP_SERVER_FAILED, {"server": server_name, "reason": decision.reason})
            mcp_manager.register_boot_failure(server_name, decision.reason)
            continue

        starts.append(
            ServerStart(server_name, partial(mcp_manager.setup_from_config, cfg), repr(cfg))
        )

    running: list[str] = []
    if definitions is not None:
        disabled = {name for name, enabled in _mcp_enabled_map.items() if not enabled}
        starts, running = reconcile_mcp_servers(mcp_manager, starts, definitions, disabled)
    for name in running:
        tool_count = mcp_manager.get_server_tool_count(name)
        emit(MCP_SERVER_READY, {"server": name, "tool_count": tool_count})
    for name, started in start_side_by_side(starts):
        if started:
            tool_count = mcp_manager.get_server_tool_count(name)
            emit(MCP_SERVER_READY, {"server": name, "tool_count": tool_count})
        else:
            emit(MCP_SERVER_FAILED, {"server": name, "reason": "startup failed"})


# ==========================================
# Durable execution helpers
# ==========================================

_SWEEP_INTERVAL_SECONDS = 30  # how often to check for timed-out WAITING runs


def _boot_recover_runs(
    job_queue: "JobQueue",
    registry: "JobRegistry",
    wait_registry: Any,
    emit: Any,
) -> None:
    """Restart-recovery pass for durable runs.

    Scans the RunStateStore on boot and:
    - **RUNNING** runs left by a crash: lets them wait for another wake. A run whose
      conversation is gone can't be carried on, so it has failed.
    - **WAITING** runs: re-arm each WaitCondition in the in-process registry so
      EVENT/TIME/USER wakes can still fire.

    This is best-effort: any exception per run is logged and skipped so one
    corrupt record never blocks a whole boot.
    """
    try:
        from hachi.core.runtime.state import RunStatus

        with open_run_state_store() as store:
            for run in store.put_back_lost_runs():
                sessions = resolve_session_store()
                if sessions is not None and sessions.links.find(run.session_id) is None:
                    gone = "Hachi stopped or crashed during the task, and its conversation is gone."
                    store.replace(run, run.moved_to(RunStatus.FAILED, gone))
                    logger.info("_boot_recover_runs: marked crashed run %r as FAILED", run.run_id)
            waiting_runs = store.waiting()
        for run in waiting_runs:
            try:
                if run.wait is not None:
                    wait_registry.arm(run.run_id, run.wait)
                    logger.info(
                        "_boot_recover_runs: re-armed WAITING run %r (kind=%s key=%s)",
                        run.run_id,
                        run.wait.kind.value if run.wait else "?",
                        run.wait.key if run.wait else "?",
                    )
            except Exception:
                logger.warning(
                    "_boot_recover_runs: failed to re-arm run %r", run.run_id, exc_info=True
                )
    except Exception:
        logger.warning("_boot_recover_runs: recovery pass failed", exc_info=True)


def _start_timeout_sweep(
    job_queue: "JobQueue",
    registry: "JobRegistry | None",
    emit: Any,
    shared: "ProcessSharedServices | None" = None,
) -> None:
    """Start a background thread that sweeps WAITING runs past their timeout_at.

    The sweep runs every ``_SWEEP_INTERVAL_SECONDS`` seconds.  For each WAITING
    run with ``wait.timeout_at`` in the past, it enqueues a ``resume_run`` job
    with ``result={"reason": "timeout"}`` so the run wakes and can fail/complete
    gracefully rather than hanging forever.

    The thread is daemonized so it does not prevent process exit.
    """
    if shared is not None and not shared.claim_background_task("timeout_sweep"):
        return
    import threading as _threading
    import time as _time

    def _sweep_loop() -> None:
        while True:
            _time.sleep(_SWEEP_INTERVAL_SECONDS)
            try:
                _sweep_once(job_queue)
            except Exception:
                logger.debug("_start_timeout_sweep: sweep tick failed", exc_info=True)

    t = _threading.Thread(target=_sweep_loop, name="hachi-timeout-sweep", daemon=True)
    t.start()
    logger.info("_start_timeout_sweep: started (interval=%ds)", _SWEEP_INTERVAL_SECONDS)


# ==========================================
# Weekly failure-report scheduler
# ==========================================


def _read_interactions(*, limit: int) -> list[dict[str, Any]]:
    """Return the newest rows of the interaction log, from a store opened for this call."""
    store = SessionStore()
    try:
        return store.get_interactions(limit=limit)
    finally:
        store.shutdown()


def _start_eval_report_scheduler(
    store: Any,
    paths: Any,
    settings: Any,
    emit: Any,
    shared: "ProcessSharedServices | None" = None,
) -> None:
    """Start a background daemon thread that generates weekly failure reports.

    Mirrors :func:`_start_timeout_sweep` exactly: daemon thread, sleep loop,
    try/except that logs at debug level and never raises.  The thread wakes at
    most every ``min(interval_seconds, 3600)`` seconds so a 1-week interval does
    not leave the process unkillable for an hour if the thread gets stuck.

    Args:
        store:    Object with a ``get_interactions(limit=int)`` method that works
                  for as long as the process runs.
        paths:    :class:`~hachi.core.config.HachiPaths` from ``get_hachi_paths()``.
        settings: :class:`~hachi.core.config.EvalReportSettings` validated from
                  config.
        emit:     The ``emit_runtime_event`` callable already in scope in
                  ``boot_agent``.
        shared:   Optional process-level singleton container used to start the
                  scheduler thread at most once per process.
    """
    if shared is not None and not shared.claim_background_task("eval_report_scheduler"):
        return
    import threading as _threading
    import time as _time

    from hachi.core.eval.scheduled_report import maybe_generate_report

    out_dir = paths.state_dir / "eval-reports"
    marker_path = out_dir / ".last_report.json"
    sleep_seconds = min(settings.interval_seconds, 3600)

    def _report_loop() -> None:
        while True:
            _time.sleep(sleep_seconds)
            try:
                maybe_generate_report(
                    store,
                    out_dir=out_dir,
                    marker_path=marker_path,
                    interval_seconds=settings.interval_seconds,
                    limit=settings.limit,
                    emit=lambda name, payload: emit(name, payload),
                )
            except Exception:
                logger.debug("_start_eval_report_scheduler: tick failed", exc_info=True)

    t = _threading.Thread(target=_report_loop, name="hachi-eval-report", daemon=True)
    t.start()
    logger.info(
        "_start_eval_report_scheduler: started (interval=%ds, sleep=%ds)",
        settings.interval_seconds,
        sleep_seconds,
    )


def _sweep_once(
    job_queue: "JobQueue",
    now: "Any | None" = None,
    store: "Any | None" = None,
) -> list[str]:
    """Sweep WAITING runs whose timeout_at is in the past.

    Args:
        job_queue: Queue to enqueue ``resume_run`` wake jobs.
        now:       Override "current time" as a ``datetime.datetime`` (for
                   deterministic tests). When ``None``, uses ``datetime.UTC`` now.
        store:     Optional ``RunStateStore`` override (for testing). When ``None``,
                   uses the default store (platform data dir).

    Returns:
        List of run_ids that were swept (woken with timeout result).
    """
    import datetime

    from hachi.jobs import Job, JobStatus

    _now = now or datetime.datetime.now(datetime.UTC)
    swept: list[str] = []

    try:
        with contextlib.ExitStack() as _stack:
            active_store = store or _stack.enter_context(open_run_state_store())
            waiting = active_store.waiting()
        for run in waiting:
            if run.wait is None or run.wait.timeout_at is None:
                continue
            try:
                timeout_dt = datetime.datetime.fromisoformat(run.wait.timeout_at)
                # Ensure both are offset-aware for comparison.
                if timeout_dt.tzinfo is None:
                    timeout_dt = timeout_dt.replace(tzinfo=datetime.UTC)
            except Exception:
                continue  # malformed timeout_at: skip

            if _now >= timeout_dt:
                try:
                    job = Job(
                        job_id="",
                        name=f"timeout_sweep:{run.run_id[:8]}",
                        handler_name="resume_run",
                        payload={
                            "run_id": run.run_id,
                            "result": {
                                "reason": "timeout",
                                "wait_kind": run.wait.kind.value if run.wait else "unknown",
                                "timeout_at": run.wait.timeout_at if run.wait else None,
                            },
                        },
                        status=JobStatus.PENDING,
                        session_id=run.session_id,
                    )
                    job_queue.enqueue(job)
                    swept.append(run.run_id)
                    logger.info(
                        "_sweep_once: timed-out WAITING run %r swept (timeout_at=%s)",
                        run.run_id,
                        run.wait.timeout_at if run.wait else "?",
                    )
                except Exception:
                    logger.warning(
                        "_sweep_once: failed to enqueue timeout wake for run %r",
                        run.run_id,
                        exc_info=True,
                    )
    except Exception:
        logger.debug("_sweep_once: store read failed", exc_info=True)

    return swept


# ==========================================
# OG Graph helper (used by AgentSession.snapshot_og_graph and the pre-session fallback)
# ==========================================


def og_graph_from_engine(skill_engine: Any) -> dict[str, Any]:
    """Build the ObjectGraph node-graph dict from a :class:`SkillEngine` instance.

    Iterates all parsed OGNode objects from *skill_engine*, computing per-pass
    token estimates (index/dense/full) and classifying each node as ``root``,
    ``skill``, or ``leaf``.

    This is a module-level helper so it can be used both by
    :meth:`AgentSession.snapshot_og_graph` (active session) and by
    :meth:`_InProcessGatewayRuntime.get_og_graph` (pre-session fallback via the
    process-shared services skill engine).

    Args:
        skill_engine: A :class:`~hachi.og_engine.engine.SkillEngine` instance whose
            nodes have already been loaded.

    Returns:
        Dict with key ``nodes`` (list of node dicts) and ``count`` (int).
    """
    from hachi.og_engine.engine import estimate_tokens

    all_nodes = skill_engine.get_all_nodes()

    # Precompute the set of all node names that are referenced by other nodes'
    # ``requires`` lists, used for leaf classification below.
    referenced_names: set[str] = set()
    for node in all_nodes:
        for dep in node.requires:
            referenced_names.add(dep)

    result_nodes: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for node in all_nodes:
        # Multiple skill files can each define a node with the same bare name
        # (e.g. every role brain has an "identity" node). The graph is keyed by
        # bare name and edges reference bare names via ``requires``, so collapse
        # duplicate names to keep node ids unique for the OG Explorer (otherwise
        # the diagram overlaps nodes and React warns about duplicate keys).
        if node.name in seen_names:
            continue
        seen_names.add(node.name)

        # Pass-1 (index) token estimate: name + keywords.
        index_tokens = estimate_tokens(node.name + " " + ", ".join(node.keywords))

        # Pass-2 (dense) token estimate: dense summary block.
        dense_tokens = estimate_tokens(node.dense or node.summary or "")

        # Pass-3 (full) token estimate: sum all heavy content blocks.
        heavy_parts: list[str] = []
        if node.full:
            heavy_parts.append(node.full)
        if node.steps:
            heavy_parts.append("\n".join(node.steps))
        if node.code_blocks:
            heavy_parts.append("\n".join(node.code_blocks.values()))
        if node.table:
            heavy_parts.append(node.table)
        if node.list_items:
            heavy_parts.append("\n".join(node.list_items))
        if node.example:
            heavy_parts.append(node.example)
        if node.assertions:
            heavy_parts.append("\n".join(node.assertions))
        if node.note:
            heavy_parts.append(node.note)
        full_tokens = estimate_tokens("\n".join(heavy_parts))

        # Node kind classification.
        if node.role in {"root", "brain"} or node.name == "brain":
            kind = "root"
        elif not node.requires and node.name not in referenced_names:
            kind = "leaf"
        else:
            kind = "skill"

        result_nodes.append(
            {
                "id": node.name,
                "name": node.name,
                "kind": kind,
                "index": index_tokens,
                "dense": dense_tokens,
                "full": full_tokens,
                "deps": list(node.requires),
            }
        )

    return {"nodes": result_nodes, "count": len(result_nodes)}


# ==========================================
# Boot Sequence
# ==========================================


def _get_or_create_shared_scheduler(shared: Any, schedules_file: "Path") -> Scheduler:
    """Return the one process-wide :class:`Scheduler` over *schedules_file*.

    With a private per-session ``Scheduler(ScheduleStore(...))``, two sessions in
    the same process would each run their own in-memory copy of the same on-disk
    schedule store: both would independently fire a due schedule (double-fire)
    and each one's writes could clobber the other's (lost updates).
    Mirrors the existing ``routing_store``/``event_bus`` lazy-singleton pattern
    on :class:`~hachi.gateway.shared_services.ProcessSharedServices`.
    """
    if getattr(shared, "scheduler", None) is None:
        shared.scheduler = Scheduler(ScheduleStore(schedules_file))
    return shared.scheduler  # type: ignore[no-any-return]


def _apply_observability_settings(
    obs_cfg: Any,
    events_cfg: Any,
) -> None:
    """Wire [observability] config into tracing + metrics at boot (BB-73).

    Must be called AFTER config is loaded and _events_cfg is parsed, not earlier.
    Never calls load_config() a second time; accepts already-parsed objects.

    Args:
        obs_cfg:    Parsed ObservabilitySettings (enabled, exporter, endpoint, metrics_enabled).
        events_cfg: Parsed EventsSettings (bus_funnel).
    """
    if not obs_cfg.enabled:
        return

    from hachi.core.obs import metrics as _metrics
    from hachi.core.obs import tracing as _tracing

    _tracing.setup_from_config(obs_cfg.exporter, obs_cfg.endpoint)

    if obs_cfg.metrics_enabled:
        _metrics.setup_from_config(obs_cfg.exporter, obs_cfg.endpoint)

    # Wire JSON logging when log_format="json".
    log_fmt = getattr(obs_cfg, "log_format", "text")
    if log_fmt == "json":
        from hachi.core.obs.logging_setup import setup_logging as _setup_logging

        _setup_logging(log_format="json")

    if not events_cfg.bus_funnel:
        logger.warning(
            "boot_agent: [observability] enabled=true but [events] bus_funnel=false. "
            "Direct spans/metrics/logging still work; sink-based attribute enrichment is "
            "unavailable until bus_funnel is re-enabled."
        )


def _make_boot_client(
    provider_config: dict[str, Any],
    secret_store: SecretStore | None,
    max_tokens: int,
) -> BaseLLMClient:
    """Build the provider client for boot, tolerating a machine with no credential.

    Eager construction would make a missing key a *boot* failure: ``POST /sessions``
    would answer 500, so memory CRUD, config actions and the cockpit UI would all be
    dead on a keyless box even though none of them call the model. It would also
    contradict CONTRIBUTING.md ("No API key is needed to develop or to run the test
    suite") and the CLAUDE.md rule that credentials resolve lazily, at call time.

    So: a resolution failure yields an :class:`UnconfiguredLLMClient` that boots and
    raises an actionable :class:`~hachi.core.llm._client.LLMNotConfiguredError` on the first
    generation. With a resolvable credential, the real client is built here.

    This mirrors the degradation ``boot_agent`` already applies to the routed default
    model (log loudly, keep booting) rather than inventing a second policy.

    Args:
        provider_config: Resolved provider config (``kind``/``model``/secret refs).
        secret_store: Secret store for ``api_key_ref`` resolution, or None.
        max_tokens: Max output tokens for the client.

    Returns:
        The real provider client, or a placeholder that defers the failure.
    """
    try:
        return create_llm_client(provider_config, secret_store=secret_store, max_tokens=max_tokens)
    except CLIENT_ERRORS as exc:
        # Also covers "Unsupported provider kind": a bad config must not make the
        # whole session unopenable; the turn-level error explains it.
        logger.warning(
            "Boot: provider client for kind=%r model=%r is not usable (%s); "
            "booting with an unconfigured client. The first turn will explain how to "
            "configure a provider.",
            provider_config.get("kind", "anthropic"),
            provider_config.get("model", "?"),
            exc,
        )
        return UnconfiguredLLMClient(explain_address_mistake(exc) or str(exc))


def _save_missing_episodes(provider: MemoryProvider, store: SessionStore) -> None:
    """Save the digests that an earlier process had no time for."""
    try:
        save_missing_episodes(provider, store)
    except Exception:
        # Boundary: Hachi starts without them, and their messages can still be searched.
        logger.warning("Could not save the digests of earlier conversations", exc_info=True)


def _set_up_integrations(skill_engine: SkillEngine) -> tuple[IntegrationRuntime, int]:
    """Return the direct integrations that the skill files declare, and how many are ready."""
    integrations = IntegrationRuntime()
    for node in skill_engine.get_nodes_by_role("env"):
        integrations.load_env_node(node)
    nodes = skill_engine.get_nodes_by_role("integration")
    return integrations, sum(1 for node in nodes if integrations.setup_integration(node))


def boot_agent(
    on_event: Callable[..., None] | None = None,
    on_permission_request: Callable[[PermissionRequest], PermissionDecision] | None = None,
    resume_session_id: str | None = None,
    session_id: str | None = None,
    approval_timeout: float = APPROVAL_TIMEOUT_SECONDS,
) -> AgentSession:
    """Factory function to initialize and boot the Hachi agent.

    Boot Sequence:
        0. Load device permissions (PermissionGate)
        1. Load config and brain.og
        2. Initialize Skill Engine (index all .og files)
        3. Load env credentials + direct integrations
        4. Start MCP servers (with dynamic filesystem paths from permissions)
        5. Build the base system prompt (including permission context)
        6. Register all tools (OS tools gated by PermissionGate)
        7. Initialize Memory
        8. Create the Execution Loop

    Args:
        on_event: Optional callback for real-time UI event rendering.
        on_permission_request: Optional callback that decides permission requests,
            for example by asking the user.
        resume_session_id: The id of a persisted session whose history the new
            session starts from, or None for a fresh session. When it is the
            conversation of *session_id*, the new session carries it on instead of
            copying it.
        session_id: The gateway session, whose client can answer permission requests
            when *on_permission_request* is None.
        approval_timeout: Seconds a request waits for that answer before it is denied.

    Returns:
        An active AgentSession ready to receive user input.
    """
    # Enable OpenTelemetry tracing when HACHI_TRACING is set (no-op otherwise).
    configure_from_env()

    read_models = RuntimeReadModelStore()

    # ------------------------------------------------------------------
    # EventBus funnel (gated behind [events] bus_funnel=true)
    #
    # When the flag is OFF (default): the two closures below are called
    # directly, with no bus in between.
    #
    # When the flag is ON: an EventBus is instantiated; the same two consumers
    # (read-models append + SSE/TUI surface) are registered as sync subscribers
    # in the same order, so publish() produces identical output by construction.
    # emit_runtime_event / relay_event are then re-bound to publish through the bus.
    # ------------------------------------------------------------------
    _event_bus: Any = None  # EventBus | None; exposed on ProcessSharedServices below

    def emit_runtime_event(name: str, payload: dict[str, Any] | None = None) -> None:
        event = RuntimeEvent(name=name, payload=payload or {}, timestamp=now_iso())
        read_models.append_event(event)
        if on_event:
            on_event(event.name, event.payload)

    def relay_event(event_type: str, payload: dict[str, Any] | None = None) -> None:
        envelopes = adapt_event(event_type, payload)
        for envelope in envelopes:
            event = envelope.primary
            read_models.append_event(event)
            if on_event:
                on_event(event.name, event.payload)
                for alias in envelope.legacy_aliases:
                    on_event(alias, event.payload)

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "permissions",
            "index": 1,
            "total": 11,
            "message": "Loading device permissions",
        },
    )

    # 0. Inspect pre-boot settings.toml / device-permissions.og before ensure_workspace()
    # writes default settings.toml so an existing .og file is never silently escalated.
    permissions_file = get_workspace_dir() / "device-permissions.og"
    write_missing_permissions(permissions_file)
    permissions = permissions_in_force(permissions_file)
    gate = permissions.gate
    if permissions.notice:
        logger.warning("Permission tier: %s", permissions.notice)
    runtime_gate: Any
    runtime_gate, action_approver = build_session_permissions(
        gate, emit_runtime_event, on_permission_request, session_id, approval_timeout
    )

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "config",
            "index": 2,
            "total": 11,
            "message": "Loading config and brain prompt",
        },
    )

    # 1. Load Local Configuration and Brain, then reconcile PermissionGate + ActionApprover.
    # The routing version comes first, so the session also adopts a routing that is saved
    # while it starts.
    routing_version = ProcessSharedServices.routing_version()
    config = load_config()
    brain_prompt = load_brain()

    _perms_cfg = (
        config.get("permissions", {}) if isinstance(config.get("permissions"), dict) else {}
    )
    _ask_before_policy = AskBeforePolicy.from_config(_perms_cfg.get("ask_before"))

    provider_config = config.get("provider", {})
    model_name = provider_config.get("model") or config.get("agent", {}).get("model", DEFAULT_MODEL)
    max_tokens = config.get("agent", {}).get("max_tokens", 8192)

    # ------------------------------------------------------------------
    # EventBus funnel: rebind emit/relay through the bus when
    # [events] bus_funnel=true.  The two sync subscribers below are the same
    # consumers as the direct-call path, registered in the same order, so
    # SSE/TUI output is byte-identical by construction.
    # ------------------------------------------------------------------
    from hachi.core.config import (
        EvalReportSettings,
        EventsSettings,
        JobsSettings,
        RetentionSettings,
    )

    _events_cfg = EventsSettings.model_validate(config.get("events", {}))
    _jobs_cfg = JobsSettings.model_validate(config.get("jobs", {}))

    # BB-73: wire [observability] config into tracing + metrics.
    from hachi.core.config import ObservabilitySettings as _ObsSettings

    _obs_cfg = _ObsSettings.model_validate(config.get("observability", {}))
    _apply_observability_settings(_obs_cfg, _events_cfg)

    _shared = ProcessSharedServices.get_or_create(config, str(get_hachi_paths().data_dir))
    job_queue: JobQueue = _shared.ensure_job_queue()

    if _events_cfg.bus_funnel:
        from hachi.core.events import EventBus

        _event_bus = EventBus(job_queue=job_queue)

        def _read_models_sink(event: RuntimeEvent) -> None:
            read_models.append_event(event)

        def _surface_sink(event: RuntimeEvent) -> None:
            if on_event:
                on_event(event.name, event.payload)

        _event_bus.subscribe("*", _read_models_sink, mode="sync", name="read-models")
        _event_bus.subscribe("*", _surface_sink, mode="sync", name="surface")

        from hachi.core.obs.sink import ObservabilitySink

        _event_bus.subscribe("*", ObservabilitySink().handle, mode="sync", name="observability")

        # Rebind emit_runtime_event to publish through the bus.
        def emit_runtime_event(  # type: ignore[misc]  # noqa: F811
            name: str, payload: dict[str, Any] | None = None
        ) -> None:
            event = RuntimeEvent(name=name, payload=payload or {}, timestamp=now_iso())
            _event_bus.publish(event)

        # Rebind relay_event: publish primary events through the bus (so all
        # subscribers see them) and call on_event directly for legacy aliases
        # (aliases are NOT appended to read_models, matching the direct-call path).
        def relay_event(  # type: ignore[misc]  # noqa: F811
            event_type: str, payload: dict[str, Any] | None = None
        ) -> None:
            envelopes = adapt_event(event_type, payload)
            for envelope in envelopes:
                _event_bus.publish(envelope.primary)
                # Aliases: on_event only, never read_models (same as the direct-call path).
                if on_event and envelope.legacy_aliases:
                    for alias in envelope.legacy_aliases:
                        on_event(alias, envelope.primary.payload)

        logger.info("boot_agent: EventBus funnel active (bus_funnel=true)")
    # ------------------------------------------------------------------
    # End EventBus funnel wiring
    # ------------------------------------------------------------------

    capability_registry = _build_capability_registry(config)
    enabled_capabilities = [item.id for item in capability_registry.iter_enabled()]
    for capability_id in enabled_capabilities:
        install_optional_skill_pack(capability_id)

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "skills",
            "index": 3,
            "total": 11,
            "message": "Indexing .og skills",
        },
    )

    # Publish the EventBus on the shared singleton so resume.py and the
    # observability sink can find it via ProcessSharedServices.instance().
    if _event_bus is not None:
        _shared.event_bus = _event_bus

    if _shared.skill_engine is not None:
        skill_engine = _shared.skill_engine
    else:
        # Fallback: create a fresh engine (should not happen after the first boot).
        skill_engine = SkillEngine(agent_role="orchestrator")
        skills_dir = get_skills_dir()
        skill_engine.load_directory(skills_dir)

    skill_count = skill_engine.node_count

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "integrations",
            "index": 4,
            "total": 11,
            "message": "Initializing direct integrations",
        },
    )

    # 3. Initialize the Integration Runtime (direct SMTP/HTTP connections)
    integrations, integration_count = _set_up_integrations(skill_engine)

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "mcp",
            "index": 5,
            "total": 11,
            "message": "Starting MCP servers",
        },
    )

    # 4. Reuse the process-shared MCP Manager (configured once per process, BB-363).
    # Pass the raw config dict so TOML [mcp_servers] entries are also started.
    tool_servers = reload_tool_servers(skill_engine)
    mcp_manager = _shared.ensure_mcp_configured(
        lambda mgr: _configure_mcp_servers(
            tool_servers,
            mgr,
            gate,
            emit_runtime_event,
            config=config,
            definitions=_shared.mcp_definitions,
        )
    )
    mcp_tool_count = mcp_manager.total_tool_count

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "native_integrations",
            "index": 6,
            "total": 11,
            "message": "Resolving optional capabilities",
        },
    )

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "prompt",
            "index": 7,
            "total": 11,
            "message": "Building system prompt",
        },
    )

    # 5. Collect stable-base ingredients (prompt assembled after tool registration below)
    total_tools = integration_count + mcp_tool_count
    _permission_block = runtime_gate.get_system_prompt_injection()
    capability_snapshot = capability_registry.status_snapshot()
    _capability_block = str(capability_snapshot) if capability_snapshot else ""

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "llm",
            "index": 8,
            "total": 11,
            "message": "Initializing LLM client",
        },
    )

    # 6. Initialize the LLM Provider
    secret_store = create_default_secret_store()
    client = _make_boot_client(provider_config, secret_store, max_tokens)

    # Sub-agents reuse the SAME resolved provider credentials as the main agent so
    # delegation never fails with "ANTHROPIC_API_KEY must be provided". For Anthropic
    # we drop to a cheaper model to keep delegation cost-aware, if the settings permit it;
    # other providers keep the user's configured model.
    sub_agent_model = small_model(ProviderSettings.model_validate(provider_config))
    sub_agent_provider = {**provider_config, "model": sub_agent_model}
    sub_agent_client = _make_boot_client(sub_agent_provider, secret_store, 4096)

    # 6b. Build routing infrastructure (behind [routing] flag; absent = back-compat).
    # ProviderRegistry → ModelRegistry → RoutingPolicy → ModelRouter.
    # When [routing] is absent, the policy synthesizes a single-model-for-all-caps
    # mapping and default_client() returns the existing `client` unchanged.
    _model_router = None
    _provider_registry = None
    try:
        from hachi.core.llm import ModelRegistry, ModelRouter, RoutingPolicy, limit_first_answer
        from hachi.core.providers.registry import ProviderRegistry
        from hachi.core.resilience import RetryPolicy

        _resolved_cfg = ResolvedConfig.model_validate(config)
        _provider_registry = ProviderRegistry.from_config(_resolved_cfg, secret_store)
        _shared.provider_registry = _provider_registry
        _model_registry = ModelRegistry.build(_resolved_cfg, _provider_registry)
        _routing_policy = RoutingPolicy.from_config(_resolved_cfg)
        # Apply auto-policy if requested.
        if _routing_policy.auto:
            _routing_policy = _routing_policy.derive_auto_policy(_model_registry)
        _retry_policy = RetryPolicy.from_config(_resolved_cfg)
        limit_first_answer(client, _retry_policy.timeout_s)
        _model_router = ModelRouter(
            registry=_model_registry,
            policy=_routing_policy,
            providers=_provider_registry,
            resilience=_retry_policy,
            max_tokens=max_tokens,  # BB-117
        )

        # Give the shared RoutingConfigStore the boot snapshot, which a rollback of the
        # first saved routing restores.
        _routing_store = getattr(_shared, "routing_store", None)
        if _routing_store is not None and _routing_store.current_snapshot is None:
            from hachi.core.llm import RoutingSnapshot

            _boot_snap = RoutingSnapshot(
                registry=_model_registry,
                policy=_routing_policy,
                resilience=_retry_policy,
                version=0,
                source="boot",
            )
            _routing_store.init(_boot_snap)

        logger.info(
            "Routing boot: %d models registered; default=%s; auto=%s",
            len(_model_registry.all()),
            _routing_policy.default_model,
            _routing_policy.auto,
        )
        # Cost-governance guard (BB-30): surface the silent "every chat turn routed to
        # the priciest model" trap loudly at boot instead of letting it hide in the
        # routing table. Never changes routing; an explicit choice is respected.
        for _cost_warning in _routing_policy.costly_capability_warnings(_model_registry):
            logger.warning(_cost_warning)
            emit_runtime_event("cost.routing_warning", {"message": _cost_warning})
    except Exception:
        logger.debug(
            "Routing boot: failed to initialize routing layer; falling back to direct client",
            exc_info=True,
        )
        _model_router = None

    # Shared per-session token/cost tracker, used by the main loop AND threaded
    # into delegated sub-agents so their spend is included in the session total.
    # Pass the model registry so registry-backed pricing is used (registry seeds from
    # cost.py values, so no drift).
    _registry_for_cost = (
        _model_router._registry  # type: ignore[union-attr]
        if _model_router is not None
        else None
    )
    cost_tracker = CostTracker(registry=_registry_for_cost or SavedPrices())

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "memory",
            "index": 9,
            "total": 11,
            "message": "Initializing memory and persistence",
        },
    )

    # 7. Initialize the Memory Manager.
    # Background calls go to the user's own provider, unless the settings name another
    # model for them (BB-1420).
    settings = ResolvedConfig.model_validate(config)
    summary_client = session_background_client(settings, Capability.COMPACTION, client)
    known = _registry_for_cost and _registry_for_cost.context_window_of(model_name)
    window = known or client.context_window
    memory = MemoryManager(job_queue=job_queue, llm_client=summary_client, context_window=window)
    memory.provider_id = identify_provider(settings.provider)

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "tools",
            "index": 10,
            "total": 11,
            "message": "Registering tools",
        },
    )

    # 8. Build infrastructure objects needed for tool registration.
    # These are created before the TOOL_SPECS table so BootDeps can reference
    # fully-constructed objects rather than lazy placeholders.
    tool_registry = ToolRegistry(ToolAccess(gate.tier, gate.ask_before, action_approver))
    # File-change checkpoints give the user an undo for agent edits (rollback_changes tool).
    checkpoint_manager = CheckpointManager(get_hachi_paths().checkpoints_dir)
    # Proactive scheduling (cron/interval/once), persisted across restarts.
    # Shared across sessions in this process (see _get_or_create_shared_scheduler).
    scheduler = _get_or_create_shared_scheduler(_shared, get_hachi_paths().schedules_file)
    # Reuse process-shared Session Store (BB-363).
    session_store = _shared.ensure_session_store()

    # Long-term memory (backend-selectable): backend="sqlite" (default) or "fts5_only"
    # keep it in the .og memory files; backend="in_memory" keeps it in the process.
    from hachi.core.config import MemorySettings

    _raw_memory = config.get("memory", {})
    _memory_settings = MemorySettings.model_validate(_raw_memory)

    # Sessions share the process's memory-file provider, so each doesn't load its
    # own embedding model.
    _provider = _shared.session_memory(_memory_settings)

    # ProcessSharedServices built the keyword index and writer over the memory files
    # and wired them to the provider; the session writes through them too.
    if _shared.memory_writer is not None:
        memory.set_memory_writer(_shared.memory_writer)

    # Universal REST adapter for .og-defined APIs; built here so the rest_apis spec
    # can close over it without a circular BootDeps reference.
    credential_vault = CredentialVault(secret_store=secret_store)
    rest_adapter = UniversalRestAdapter(tool_registry, credential_vault)

    # 8b. Declarative tool registration: ordering constraints are explicit in the
    # table below, not buried in prose comments.
    # Per-session write-target lease manager (prevents concurrent delegation conflicts).
    from hachi.core.agent import LeaseManager

    _lease_manager = LeaseManager()

    # Per-session safety caps (0 = unlimited): stop a runaway loop from draining the
    # user's API budget. Read from the optional [limits] config section, else env vars.
    # Computed here (before _make_deps/registration) so the SAME caps can be threaded
    # down to register_delegation_tools -> every sub-agent's own ExecutionLoop.
    # A delegated sub-agent must never be able to silently outspend what the user
    # configured for the parent session.
    caps = resolve_enforced_caps(config.get("limits") or {})
    max_daily_cost_usd = _coerce_float(caps.max_daily_cost_usd)
    max_session_cost_usd = _coerce_float(caps.max_session_cost_usd)
    max_session_tokens = _coerce_int(caps.max_session_tokens)
    max_turn_cost_usd = _coerce_float(caps.max_turn_cost_usd)
    max_turn_tokens = _coerce_int(caps.max_turn_tokens)

    def _make_deps() -> BootDeps:
        return BootDeps(
            gate=runtime_gate,
            skill_engine=skill_engine,
            checkpoint_manager=checkpoint_manager,
            job_queue=job_queue,
            session_store=session_store,
            integrations=integrations,
            mcp_manager=mcp_manager,
            scheduler=scheduler,
            relay_event=relay_event,
            sub_agent_llm=sub_agent_client,
            cost_tracker=cost_tracker,
            provider_kind=str(provider_config.get("kind", "anthropic")),
            secret_store=secret_store,
            tool_registry=tool_registry,
            lease_manager=_lease_manager,
            router=_model_router,
            provider_registry=_provider_registry,
            session_llm=client,
            memory_provider=_provider,
            action_approver=action_approver,
            rest_adapter=rest_adapter,
            max_session_cost_usd=max_session_cost_usd,
            max_session_tokens=max_session_tokens,
            max_turn_cost_usd=max_turn_cost_usd,
            max_turn_tokens=max_turn_tokens,
        )

    deps = _make_deps()
    registrar = ToolRegistrar()
    registration_results = registrar.install(TOOL_SPECS, deps)
    raw_mcp = config.get("mcp_servers")
    disabled_mcp = {
        str(name)
        for name, entry in (raw_mcp.items() if isinstance(raw_mcp, dict) else ())
        if isinstance(entry, dict) and not entry.get("enabled", True)
    }
    for name in disabled_mcp:  # One can still run for the chats that had it before.
        mcp_manager.unregister_server_tools(name, tool_registry)
    browser_controller = registration_results.get("browser")

    # Register native capability tools lazily, with setup stubs for incomplete states.
    native_registration_count = 0
    for descriptor in capability_registry.iter_enabled():
        if descriptor.kind != "native_integration":
            continue
        if not descriptor.available or not descriptor.configured:
            _register_capability_setup_stub(tool_registry, descriptor)
            continue

        try:
            services = capability_registry.instantiate(descriptor.id, approver=action_approver)
        except Exception as exc:
            _register_capability_setup_stub(tool_registry, descriptor)
            emit_runtime_event(
                MCP_SERVER_FAILED,
                {
                    "server": descriptor.id,
                    "reason": f"capability init failed: {exc}",
                },
            )
            continue

        for service in services:
            register_labeled_tools(service, tool_registry)
            native_registration_count += 1

    # Classify tools into lazy-loading groups now that every tool is registered.
    # Per-skill REST tools were already tagged at registration (group == skill name);
    # classify() leaves those intact and stamps the rest.
    tool_registry.classify(
        core_names=set(_CORE_TOOL_NAMES),
        group_by_name=_GROUP_BY_TOOL_NAME,
        # Provider integration tools share prefixes → lazy per-provider groups.
        prefix_groups={"google_": "google", "github_": "github", "gitlab_": "gitlab"},
        default="integrations",
    )

    # BB-32: MCP tools land in "integrations" (never activated) because classify()
    # doesn't know MCP server names at call time.  Reclassify them into "mcp" so
    # activating that group exposes them to the LLM.
    _mcp_prefixes = {f"{name}_": "mcp" for name in mcp_manager._servers}
    _has_live_mcp = bool(_mcp_prefixes)
    if _has_live_mcp:
        tool_registry.reclassify_by_prefix(_mcp_prefixes)

    # Tell the model which optional domain groups it can unlock on demand. Skill
    # groups are omitted here (load_skill auto-activates those), so this lists only
    # the static domain groups (e.g. schedule, sandbox, browser, workflow).
    skill_group_names = {node.name for node in skill_engine.get_all_nodes()}
    domain_groups = sorted(tool_registry.available_groups() - {"core"} - skill_group_names)

    # 5.5 Assemble the stable base system prompt via PromptComposer (single call site).
    system_prompt = build_stable_base(
        brain_text=brain_prompt,
        skill_count=skill_count,
        integration_count=total_tools,
        permission_block=_permission_block,
        capability_block=_capability_block,
        tool_groups=list(domain_groups) if domain_groups else None,
    )

    emit_runtime_event(
        BOOT_PROGRESS,
        {
            "step": "loop",
            "index": 11,
            "total": 11,
            "message": "Finalizing execution loop",
        },
    )

    # 9. Instantiate the Brain Loop (cost_tracker created earlier, shared with sub-agents)
    # (max_daily_cost_usd / max_session_cost_usd / max_session_tokens / max_turn_cost_usd /
    # max_turn_tokens were computed earlier, before _make_deps, so they could be threaded
    # into register_delegation_tools as well.)
    # When the router is available, default_client() returns the configured model's
    # resilient client; otherwise the loop uses the primary client.
    _loop_client = client
    if _model_router is not None:
        try:
            _loop_client = _model_router.default_client()
            # Routing succeeded: report the routed default model as the session
            # model so the "last used model" badge and /spend reflect what actually
            # runs, not provider.model (the primary).
            model_name = _routing_policy.default_model or model_name
        except Exception as _route_exc:
            # The routed default model's provider is not usable (missing API key,
            # unknown/misspelled model id, etc.). Fall back to the primary client but
            # do NOT misreport the model: keep model_name as the primary provider's
            # model and warn loudly so the user learns their selection didn't take effect.
            logger.warning(
                "Routing: requested default model %r is not usable (%s); falling back "
                "to %r. Configure that provider's API key or fix the model id in "
                "[routing]/[providers].",
                getattr(_routing_policy, "default_model", "?"),
                _route_exc,
                model_name,
            )
            _loop_client = client

    loop = ExecutionLoop(
        llm_client=_loop_client,
        registry=tool_registry,
        memory=memory,
        base_system_prompt=system_prompt,
        on_event=relay_event,
        skill_engine=skill_engine,
        cost_tracker=cost_tracker,
        max_cost_usd=max_session_cost_usd,
        max_tokens=max_session_tokens,
        max_cost_per_turn=max_turn_cost_usd,
        max_tokens_per_turn=max_turn_tokens,
        router=_model_router,
        routing_store=getattr(_shared, "routing_store", None),
    )
    loop.configure_ask_before(
        AskBeforePolicy(
            spend_over_threshold=_ask_before_policy.spend_over_threshold,
            network_egress=False,
            delete_files=False,
        ),
        action_approver,
    )

    loop._applied_routing_version = routing_version

    # BB-32: if live MCP servers were present at boot, persist "mcp" as an
    # always-on group so MCP tools are visible to the LLM every turn without
    # requiring a use_tools call.
    if _has_live_mcp:
        loop._persistent_groups.add("mcp")

    # 10. Create the Session
    session = AgentSession(
        loop,
        skill_engine,
        memory,
        integrations,
        mcp_manager,
        runtime_gate,
        model_name=model_name,
        event_emitter=emit_runtime_event,
        read_models=read_models,
        job_queue=job_queue,
    )
    session.action_approver = action_approver
    _shared.attach_session(session)
    open_conversation(session, session_store, gateway_id=session_id, saved_id=resume_session_id)
    if session._session_id is not None:
        save_each_call(cost_tracker, session_store, session._session_id)
    # Propagate the daily cap to the session so _daily_cap_exceeded() can enforce it.
    if max_daily_cost_usd:
        session._max_daily_cost_usd = max_daily_cost_usd
        # The loop and its sub-agents check the cap again before each call (BB-1402).
        cost_tracker.spend_scope.daily_budget = DailyBudget(
            limit_usd=max_daily_cost_usd,
            read_ledger=lambda: session_store.get_daily_spend(today_utc_str()),
            read_recorded=lambda: cost_tracker.spend_scope.recorded_usd,
        )
    if resume_session_id:
        try:
            seeded = session.resume_from_session(resume_session_id)
            emit_runtime_event(
                SESSION_RESUMED,
                {
                    "source_session_id": resume_session_id,
                    "messages_restored": seeded,
                },
            )
        except Exception:
            # Log resume failures so they are visible even though boot continues.
            logger.warning(
                "boot_agent: session resume from %s failed; starting fresh",
                resume_session_id,
                exc_info=True,
            )
    session._sub_agent_client = sub_agent_client  # closed on shutdown alongside the main client
    title_client = session_background_client(settings, Capability.TITLE_GENERATION, client)
    caps = (max_session_tokens, max_session_cost_usd)
    session._title_client = cap_title_client(title_client, cost_tracker, caps)
    memory._llm_client = cap_session_client(
        summary_client, cost_tracker, caps, "a conversation summary", ledger_feature="compaction"
    )
    session._browser_controller = browser_controller  # closed on shutdown (no-op if never used)
    # M1: episodic recall top-k from memory settings (0 = disabled).
    session._episodic_top_k = _memory_settings.episodic_top_k
    # Stage-C: graph recall enabled flag from memory settings (default True).
    session._graph_recall = _memory_settings.graph_recall
    session.set_memory_provider(_provider)
    if _shared.claim_background_task("missing_episodes"):
        _save_missing_episodes(_provider, session_store)
    # Activate the durable title job path when the flag is on.
    if _jobs_cfg.durable_handlers:
        session._durable_title = True
    # BB-11: stash for live search-tool reload without restart.
    session._provider_registry = _provider_registry
    session._secret_store = secret_store

    # ------------------------------------------------------------------
    # JobRegistry activation
    #
    # The four named handlers are pure, self-contained, and degrade gracefully
    # (they return a "skipped:..."/"error:..." status instead of raising when a
    # service is unavailable).  MemoryManager ALWAYS enqueues fact extraction via
    # handler_name="extract_fact" (see memory.py), so the registry MUST exist even
    # when durable_handlers is off; otherwise every fact-extraction job fails with
    # "no callable func and handler_name 'extract_fact' is not in registry".
    #
    # Handler registration is therefore unconditional.  Only the durable-RUN
    # machinery (the WaitConditionRegistry + restart recovery + timeout sweep)
    # stays gated behind [jobs] durable_handlers=true.
    # ------------------------------------------------------------------
    _job_registry = build_job_registry(_event_bus)

    if _jobs_cfg.durable_handlers:
        from hachi.core.runtime.waits import get_wait_registry

        # Expose the WaitConditionRegistry on the process singleton so the
        # scheduler sweep and /runs/{id}/wake endpoint share one registry.
        _wait_registry = get_wait_registry()
        _shared.wait_registry = _wait_registry

        # Restart recovery: re-arm WAITING runs; transition crash-RUNNING runs. Only the
        # first agent does it, because later ones would take a run in progress for a crash.
        if _shared.claim_background_task("boot_recover_runs"):
            _boot_recover_runs(job_queue, _job_registry, _wait_registry, emit_runtime_event)

        from hachi.gateway.run_wakes import start_event_wait_bridge

        start_event_wait_bridge(_event_bus, _wait_registry, job_queue, _shared)

        logger.info("boot_agent: durable-run machinery active (durable_handlers=true)")
    else:
        logger.info("boot_agent: JobRegistry active with 4 handlers (durable-run machinery off)")

    # Wire reactive file.uploaded → auto_extract via EventBus.
    #
    # Decoupled from durable_handlers so reactive extraction fires whenever the
    # bus is active, regardless of whether the durable job registry is on.
    #
    # Dispatch mode:
    #   async: when durable_handlers is on, runs as a durable JobRegistry job
    #          (survives restarts; the handler name "auto_extract" is registered
    #          above in _job_registry).
    #   sync:  when durable_handlers is off, runs inline on the file-upload
    #            thread.  NOT on the turn hot path; acceptable for light workloads.
    #            The handler degrades gracefully (returns a status string on error).
    #
    # When the bus is off (_event_bus is None) no subscription is created; the
    # FilePipeline event fires into the void and extraction is triggered manually
    # or via the standalone gateway POST /files route.
    if _event_bus is not None:
        from hachi.core.events import FILE_UPLOADED as _FILE_UPLOADED_EVT
        from hachi.core.runtime.job_handlers import handle_auto_extract as _handle_auto_extract

        if _jobs_cfg.durable_handlers:
            # Async: JobRegistry routes handler_name="auto_extract" to the callable.
            _event_bus.subscribe(
                _FILE_UPLOADED_EVT,
                _handle_auto_extract,  # type: ignore[arg-type]
                mode="async",
                name="auto_extract",
            )
            _auto_extract_mode = "async (durable)"
        else:
            # Sync inline: wrap the event into kwargs the handler expects.
            def _auto_extract_sync_wrapper(event: RuntimeEvent) -> None:  # noqa: E306
                """Inline sync adapter: unpacks RuntimeEvent into handle_auto_extract kwargs."""
                _handle_auto_extract(
                    event_name=event.name,
                    event_payload=event.payload,
                    event_timestamp=event.timestamp,
                    event_sequence=0,
                    event_bus=_event_bus,
                )

            _event_bus.subscribe(
                _FILE_UPLOADED_EVT,
                _auto_extract_sync_wrapper,
                mode="sync",
                name="auto_extract",
            )
            _auto_extract_mode = "sync (inline)"

        logger.info(
            "boot_agent: file.uploaded → auto_extract subscription registered (mode=%s)",
            _auto_extract_mode,
        )

    # Start the resident job worker so background jobs (fact extraction, prefetch,
    # title generation) execute without blocking the turn path.
    # BB-72: also pass session_store + checkpoint_manager so the idle sweep can
    # prune idempotency keys, interaction_log, daily_spend, and checkpoint files.
    _retention_cfg = RetentionSettings.model_validate(config.get("retention") or {})
    _job_worker_for_session = JobWorker(
        job_queue, on_job_event=emit_runtime_event, registry=_job_registry
    )
    _resident_worker = ResidentWorkerThread(
        _job_worker_for_session,
        session_store=session_store,
        checkpoint_manager=checkpoint_manager,
        retention=_retention_cfg,
    )
    _resident_worker.start()
    session.set_resident_worker(_resident_worker)

    # "Run now" in this chat uses this runner's callback. Its thread never starts, because
    # the schedules that are due run in agents of their own (ScheduleService).
    session._schedule_runner = ScheduleRunner(
        scheduler, partial(run_in_chat, session, emit_runtime_event)
    )
    session._scheduler = scheduler  # exposed for the companion web UI

    # ------------------------------------------------------------------
    # Timeout sweep for WAITING runs.
    # When durable_handlers=true, a resident helper thread wakes every
    # _SWEEP_INTERVAL_SECONDS and sweeps timed-out runs. The sweep is a
    # standalone function, not a Schedule entry, so it doesn't clutter the
    # user's schedule list.
    # ------------------------------------------------------------------
    if _jobs_cfg.durable_handlers:
        _start_timeout_sweep(job_queue, _job_registry, emit_runtime_event, shared=_shared)

    # ------------------------------------------------------------------
    # Weekly failure-report scheduler (opt-in, default off).
    # Mirrors _start_timeout_sweep: daemon thread, sleep loop, never raises.
    # Gated by [eval_reports] enabled = true in settings.toml.
    # ------------------------------------------------------------------
    _eval_cfg = EvalReportSettings.model_validate(config.get("eval_reports", {}))
    if _eval_cfg.enabled:
        # The thread outlives this session, whose store closes with it.
        _interactions = SimpleNamespace(get_interactions=_read_interactions)
        _start_eval_report_scheduler(
            _interactions, get_hachi_paths(), _eval_cfg, emit_runtime_event, shared=_shared
        )

    emit_runtime_event(
        BOOT_COMPLETE,
        {
            "skills": skill_count,
            "integrations": integration_count,
            "native_integrations": native_registration_count,
            "capabilities": capability_snapshot,
            "mcp_servers": mcp_manager.server_count,
            "mcp_tools": mcp_tool_count,
        },
    )

    return session
