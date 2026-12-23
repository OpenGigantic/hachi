"""CockpitData: the data facade for all 12 cockpit views.

Constructed with an optional GatewayClient (None ⇒ pure-offline mode).
Every method goes through `CockpitData._call`, which falls back to the matching
placeholder_*() from hachi.client.gaps, or an empty result for an action, when
the client is missing or the call fails.
Methods NEVER raise to the caller; they always return real or placeholder data.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, TypeVar

from hachi.client.gaps import (
    placeholder_active_jobs,
    placeholder_activity,
    placeholder_agents,
    placeholder_approvals,
    placeholder_audit_log,
    placeholder_auth_targets,
    placeholder_capabilities,
    placeholder_config,
    placeholder_dashboard,
    placeholder_failed_jobs,
    placeholder_health,
    placeholder_mcp_servers,
    placeholder_mcp_tools,
    placeholder_memory,
    placeholder_models,
    placeholder_og_nodes,
    placeholder_recall,
    placeholder_routines,
    placeholder_sessions,
    placeholder_setup,
    placeholder_skills,
    placeholder_spend,
    placeholder_tool_calls,
    placeholder_trust_bar,
)
from hachi.client.gateway import GatewayError
from hachi.client.models import (
    ActivityEvent,
    AgentRow,
    Approval,
    AuditEntry,
    AuthTarget,
    Capability,
    ConfigSnapshot,
    DashboardSnapshot,
    DiffLine,
    HealthStatus,
    McpServer,
    McpTool,
    MemorySnapshot,
    ModelInfo,
    OgNode,
    RecallHit,
    Routine,
    SessionInfo,
    SetupState,
    Skill,
    SpendSnapshot,
    TaskRow,
    ToolCallRow,
    TrustBarSnapshot,
)
from hachi.client.sse import (
    RuntimeEvent,
    StreamQuery,
    follow_events,
    saved_events,
    stream_events,
)

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Iterator

    from hachi.client.gateway import GatewayClient

log = logging.getLogger(__name__)

_T = TypeVar("_T")


class CockpitData:
    """Facade that serves data to all 12 cockpit views.

    Usage::

        # Online mode: wraps gateway, falls back on error
        data = CockpitData(client)

        # Offline / test mode: pure placeholder data
        data = CockpitData(None)

    All methods are synchronous and safe to call on the Textual main thread for
    quick views; spawn a thread if you need to keep the UI responsive on slow
    connections.
    """

    def __init__(self, client: GatewayClient | None) -> None:
        self._client = client

    def _call(
        self, what: str, call: Callable[[GatewayClient], _T], fallback: Callable[[], _T]
    ) -> _T:
        """Return `call(client)`, or `fallback()` offline or when the call fails.

        This is the cockpit's boundary with the gateway: a view keeps rendering
        whatever the gateway returns.
        A `GatewayError` is an expected failure, such as the gateway being down,
        and is logged at debug level.
        Any other error means a response the client couldn't adapt, and is logged
        with its traceback.

        Args:
            what: The call to name in the log, such as `skills()`.
            call: Reads from or writes to the gateway through the client.
            fallback: Builds the result for offline mode or a failed call.
        """
        if self._client is None:
            return fallback()
        try:
            return call(self._client)
        except GatewayError as exc:
            log.debug("%s failed: %s", what, exc)
        except Exception:
            # Boundary: the cockpit's gateway calls, so one bad response can't crash a view.
            log.exception("%s failed on an unexpected error", what)
        return fallback()

    # ------------------------------------------------------------------
    # Skills view
    # ------------------------------------------------------------------

    def skills(self) -> list[Skill]:
        """Return the list of installed skills."""
        return self._call("skills()", lambda client: client.list_skills(), placeholder_skills)

    # ------------------------------------------------------------------
    # Memory view
    # ------------------------------------------------------------------

    def memory(self) -> MemorySnapshot:
        """Return the current memory snapshot (groups, blocked, proposed)."""
        return self._call("memory()", lambda client: client.get_memory(), placeholder_memory)

    def recall(self, q: str, top_k: int = 8) -> list[RecallHit]:
        """Semantic recall query against the memory vault."""
        return self._call(
            "recall()", lambda client: client.recall(q, top_k=top_k), placeholder_recall
        )

    # ------------------------------------------------------------------
    # OG / Skills inspector
    # ------------------------------------------------------------------

    def og(self) -> list[OgNode]:
        """Return all ObjectGraph nodes."""
        return self._call("og()", lambda client: client.og_graph(), placeholder_og_nodes)

    # ------------------------------------------------------------------
    # Authoring (governance / .og editor)
    # ------------------------------------------------------------------

    def authoring_targets(self) -> list[AuthTarget]:
        """Return the list of editable .og / config targets."""
        return self._call(
            "authoring_targets()",
            lambda client: client.list_authoring_targets(),
            placeholder_auth_targets,
        )

    def authoring_source(self, name: str) -> tuple[str, list[DiffLine]]:
        """Return (raw_source, diff_lines) for an authoring target."""
        return self._call(
            f"authoring_source({name!r})",
            lambda client: client.get_authoring_target(name),
            lambda: ("# offline: no source available\n", []),
        )

    # ------------------------------------------------------------------
    # Spend / Resources
    # ------------------------------------------------------------------

    def spend(self, session_id: str | None = None) -> SpendSnapshot:
        """Return the spend snapshot (turns, tidies, models)."""
        return self._call(
            "spend()", lambda client: client.get_spend(session_id=session_id), placeholder_spend
        )

    # ------------------------------------------------------------------
    # Approvals
    # ------------------------------------------------------------------

    def approvals(self) -> list[Approval]:
        """Return the list of pending approval requests."""
        return self._call(
            "approvals()", lambda client: client.list_approvals(), placeholder_approvals
        )

    def decide_approval(
        self, request_id: str, action: str, rationale: str = ""
    ) -> dict[str, object]:
        """Decide on an approval request.

        *action* must be one of: 'allow' (once), 'deny', 'always' (for the session).
        Returns the raw API response dict, or {} on error.
        """
        decision = {"allow": "allow_once", "always": "approve"}.get(action, action)
        return self._call(
            f"decide_approval({request_id!r}, {decision!r})",
            lambda client: client.decide_approval(request_id, decision, rationale=rationale),
            dict,
        )

    # ------------------------------------------------------------------
    # Audit
    # ------------------------------------------------------------------

    def audit(self, limit: int = 50) -> list[AuditEntry]:
        """Return the permission audit log."""
        return self._call(
            "audit()", lambda client: client.permissions_audit(limit=limit), placeholder_audit_log
        )

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def active_tasks(self) -> list[TaskRow]:
        """Return currently active jobs."""
        return self._call(
            "active_tasks()", lambda client: client.active_jobs(), placeholder_active_jobs
        )

    def failed_tasks(self, limit: int = 20) -> list[TaskRow]:
        """Return recently failed jobs."""
        return self._call(
            "failed_tasks()",
            lambda client: client.failed_jobs(limit=limit),
            placeholder_failed_jobs,
        )

    # ------------------------------------------------------------------
    # Schedules / Routines
    # ------------------------------------------------------------------

    def routines(self) -> list[Routine]:
        """Return scheduled routines."""
        return self._call(
            "routines()", lambda client: client.list_schedules(), placeholder_routines
        )

    # ------------------------------------------------------------------
    # Sub-agents
    # ------------------------------------------------------------------

    def agents(self, top_k: int = 10) -> list[AgentRow]:
        """Return sub-agent reports."""
        return self._call(
            "agents()", lambda client: client.subagent_reports(top_k=top_k), placeholder_agents
        )

    # ------------------------------------------------------------------
    # Runtime activity
    # ------------------------------------------------------------------

    def activity(self, session_id: str | None = None, limit: int = 100) -> list[ActivityEvent]:
        """Return recent activity events."""
        return self._call(
            "activity()",
            lambda client: client.runtime_events(session_id=session_id, limit=limit)[0],
            placeholder_activity,
        )

    def tool_calls(self, session_id: str | None = None, limit: int = 100) -> list[ToolCallRow]:
        """Return recent tool call rows."""
        return self._call(
            "tool_calls()",
            lambda client: client.runtime_events(session_id=session_id, limit=limit)[1],
            placeholder_tool_calls,
        )

    # ------------------------------------------------------------------
    # Capabilities / Connections
    # ------------------------------------------------------------------

    def capabilities(self) -> list[Capability]:
        """Return the list of integration capabilities."""
        return self._call(
            "capabilities()", lambda client: client.list_capabilities(), placeholder_capabilities
        )

    def set_capability(self, cap_id: str, *, enabled: bool) -> dict[str, object]:
        """Toggle a capability on or off. Returns raw API dict or {} on error."""
        return self._call(
            f"set_capability({cap_id!r}, {enabled!r})",
            lambda client: client.set_capability_enabled(cap_id, enabled=enabled),
            dict,
        )

    def mcp(self) -> tuple[list[McpServer], list[McpTool]]:
        """Return the MCP server + tool inventory."""
        return self._call(
            "mcp()",
            lambda client: client.mcp_inventory(),
            lambda: (placeholder_mcp_servers(), placeholder_mcp_tools()),
        )

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    def sessions(self, limit: int = 10) -> list[SessionInfo]:
        """Return recent sessions."""
        return self._call(
            "sessions()", lambda client: client.list_sessions(limit=limit), placeholder_sessions
        )

    # ------------------------------------------------------------------
    # Config / Models / Setup
    # ------------------------------------------------------------------

    def config(self) -> ConfigSnapshot:
        """Return the current gateway configuration."""
        return self._call("config()", lambda client: client.get_config(), placeholder_config)

    def models(self) -> list[ModelInfo]:
        """Return the list of available models."""
        return self._call("models()", lambda client: client.list_models(), placeholder_models)

    def setup(self) -> SetupState:
        """Return the setup wizard state."""
        return self._call("setup()", lambda client: client.get_setup(), placeholder_setup)

    def health(self) -> HealthStatus:
        """Return the gateway health status."""
        return self._call("health()", lambda client: client.health(), placeholder_health)

    # ------------------------------------------------------------------
    # Live status
    # ------------------------------------------------------------------

    @property
    def is_live(self) -> bool:
        """True when a gateway client is attached (online mode, not placeholders)."""
        return self._client is not None

    @property
    def client(self) -> GatewayClient | None:
        """The underlying gateway client, or None in offline mode."""
        return self._client

    # ------------------------------------------------------------------
    # Memory CRUD
    # ------------------------------------------------------------------

    def add_fact(self, group: str, text: str) -> dict[str, object]:
        """Add a fact to the vault collection *group*. Returns {} on error/offline.

        Args:
            group: Collection name (core_memory | user_profile | agent_profile).
            text:  Plain-text fact to persist.
        """
        return self._call(
            f"add_fact({group!r}, ...)",
            lambda client: client.add_memory_fact(group, text),
            dict,
        )

    def delete_fact(self, fact_id: str) -> dict[str, object]:
        """Delete the vault fact with *fact_id*. Returns {} on error/offline.

        Args:
            fact_id: The SHA-256 content hash returned by the add endpoint.
        """
        return self._call(
            f"delete_fact({fact_id!r})",
            lambda client: client.delete_memory_fact(fact_id),
            dict,
        )

    # ------------------------------------------------------------------
    # Config mutations
    # ------------------------------------------------------------------

    def switch_model(self, model: str) -> dict[str, object]:
        """Switch the active provider model via PUT /config/provider. Returns {} on error/offline.

        Args:
            model: The model identifier string (e.g. ``"claude-haiku-4-5"``).
        """
        return self._call(
            f"switch_model({model!r})",
            lambda client: client.set_provider({"provider": {"model": model}}),
            dict,
        )

    def change_tier(self, tier: str) -> dict[str, object]:
        """Change the permission tier via PUT /config/permissions. Returns {} on error/offline.

        Args:
            tier: One of ``sandbox``, ``guided``, ``unrestricted``.
        """
        return self._call(
            f"change_tier({tier!r})",
            lambda client: client.set_permissions({"permissions": {"tier": tier}}),
            dict,
        )

    # ------------------------------------------------------------------
    # Authoring actions
    # ------------------------------------------------------------------

    def authoring_apply(self, name: str) -> dict[str, object]:
        """Apply the pending patch for an authoring target. Returns {} on error/offline."""
        return self._call(
            f"authoring_apply({name!r})", lambda client: client.apply_authoring(name), dict
        )

    def authoring_revert(self, name: str) -> dict[str, object]:
        """Revert an authoring target to disk. Returns {} on error/offline."""
        return self._call(
            f"authoring_revert({name!r})", lambda client: client.revert_authoring(name), dict
        )

    # ------------------------------------------------------------------
    # Chat session (live), used by ChatView's streaming worker
    # ------------------------------------------------------------------

    def start_session(self) -> str | None:
        """Create a chat session and return its id, or None offline/on error."""
        return self._call("start_session()", _new_session_id, lambda: None)

    def send(
        self,
        session_id: str,
        text: str,
        timeout: float | None = None,
        request_id: str | None = None,
    ) -> dict[str, object]:
        """Send a chat message to *session_id* and raise if the gateway rejects it.

        The first event of its turn repeats *request_id*.
        """
        if self._client is None:
            raise GatewayError("No gateway connection is available.")
        return self._client.send_message(session_id, text, timeout, request_id)

    def interrupt(self, session_id: str) -> None:
        """Stop the running turn of *session_id*, and raise if the gateway can't."""
        if self._client is None:
            raise GatewayError("No gateway connection is available.")
        if not self._client.interrupt_session(session_id):
            raise GatewayError("The gateway doesn't run this conversation anymore.")

    def history(self, session_id: str) -> list[RuntimeEvent]:
        """Return the events of a saved conversation, and raise if they can't be read."""
        if self._client is None:
            raise GatewayError("No gateway connection is available.")
        return saved_events(self._client, session_id)

    def stream(
        self,
        session_id: str,
        after: int = 0,
        stop_event: threading.Event | None = None,
    ) -> Iterator[RuntimeEvent]:
        """Yield runtime events for *session_id* over SSE (empty iterator offline).

        Intended to run inside a Textual thread worker; pass a ``stop_event`` to
        cancel the stream cleanly when the view unmounts or the turn is interrupted.
        With one, the events continue until it is set (BB-374).
        """
        if self._client is None:
            empty: list[RuntimeEvent] = []
            return iter(empty)
        if stop_event is not None:
            return follow_events(self._client, session_id, after=after, stop_event=stop_event)
        return stream_events(
            self._client, session_id, StreamQuery(after=after), stop_event=stop_event
        )

    # ------------------------------------------------------------------
    # Aggregates (assembled here; no single gateway endpoint)
    # ------------------------------------------------------------------

    def trust_bar(self) -> TrustBarSnapshot:
        """Assemble the TrustBarSnapshot from multiple gateway calls.

        Combines config (tier/model/safety) + pending approval count +
        active job count + total spend cost.  Falls back to placeholder
        on any error.
        """
        return self._call("trust_bar()", _live_trust_bar, placeholder_trust_bar)

    def dashboard(self) -> DashboardSnapshot:
        """Assemble the DashboardSnapshot.

        Combines active_jobs + approvals + sessions + trust_bar.
        Falls back to placeholder on any error.
        """
        return self._call(
            "dashboard()",
            lambda client: DashboardSnapshot(
                active_jobs=tuple(client.active_jobs()),
                pending_approvals=tuple(client.list_approvals()),
                recent_sessions=tuple(client.list_sessions(limit=5)),
                trust_bar=self.trust_bar(),
            ),
            placeholder_dashboard,
        )


def _new_session_id(client: GatewayClient) -> str | None:
    """Create a cockpit chat session and return its id, or None when the gateway gives none."""
    resp = client.create_session(client_id="cockpit", surface="tui")
    sid = resp.get("session_id") or resp.get("id")
    return str(sid) if sid else None


def _live_trust_bar(client: GatewayClient) -> TrustBarSnapshot:
    """Read config, approvals, active jobs, and spend, in that order, into a TrustBarSnapshot."""
    return TrustBarSnapshot.from_parts(
        client.get_config(), client.list_approvals(), client.active_jobs(), client.get_spend()
    )
