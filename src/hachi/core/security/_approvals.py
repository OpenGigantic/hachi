"""Action approval gate.

Tier-gated approval system for destructive actions.  Provides a stable
Protocol/ABC for approvers and three concrete implementations:

- ``PolicyApprover``: no human connected; allow at ``unrestricted``, deny otherwise.
- ``HandlerApprover``: TUI path; delegates to an in-process callable.
- ``RegistryApprover``: gateway/channel path; parks the request in
  ``PendingApprovalRegistry`` and blocks until the gateway endpoint resolves it.

Public API consumed by the gateway's approval endpoints:
    get_approval_registry() -> PendingApprovalRegistry
    registry.list_pending() -> list[dict]
    registry.resolve(request_id: str, decision: PermissionDecision) -> bool

Threading contract
------------------
``RegistryApprover.require()`` calls ``PendingApprovalRegistry.wait()``, which
calls ``threading.Event.wait(timeout=...)``, a **synchronous blocking call**.

* **Gateway / FastAPI path**: ``fastapi_app.py`` dispatches every agent turn via
  ``anyio.to_thread.run_sync(...)``, so ``require()`` always runs inside an anyio
  worker thread.  The asyncio event loop is never blocked directly.

* **Remaining risk**: under many concurrent unanswered approvals, each
  blocked ``require()`` call holds one worker thread for up to ``timeout`` seconds.
  The anyio default thread pool cap is 40.  Callers that can drive an async context
  should prefer :meth:`RegistryApprover.require_async` which awaits
  :meth:`PendingApprovalRegistry.wait_async` instead; ``wait_async`` uses
  ``anyio.to_thread.run_sync`` so it releases the calling coroutine (no loop
  stall) while still occupying exactly one worker thread, keeping the thread-count
  exposure identical but allowing the asyncio scheduler to interleave other work
  freely.

* **Timeout / cleanup**: :meth:`PendingApprovalRegistry.wait` (and ``wait_async``)
  call :meth:`~PendingApprovalRegistry._cleanup` automatically on timeout so that
  a never-answered request cannot pin a thread slot indefinitely **and** cannot
  accumulate in ``_entries`` and leak memory.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Protocol, runtime_checkable

import anyio

from hachi.core.security._ask_before import NEEDS_A_PERSON, NO_SWITCHES, AskBeforePolicy
from hachi.core.security._permissions import (
    PermissionDecision,
    PermissionRequest,
    permissions_hint,
)

# The action of a request to go on after a turn reached its cost cap.
SPEND_ACTION = "spend_over_threshold"

# ==========================================
# Protocol
# ==========================================


@runtime_checkable
class ActionApprover(Protocol):
    """Protocol for all action approvers.

    Concrete implementations must implement ``require``.  The return value is
    ``(approved, reason)`` where *reason* is shown to the user or logged.
    """

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Gate a single destructive action.

        Args:
            action:  Canonical action name, e.g. ``"send_email"``, ``"trash_file"``.
            summary: Short human-readable description of what would happen.
            detail:  Optional extended context for the approval UI.

        Returns:
            ``(True, reason)`` if the action is approved, ``(False, reason)`` if denied.
        """
        ...


# ==========================================
# Pending Approval Registry
# ==========================================


class _PendingEntry:
    """Internal entry tracking one pending approval request."""

    __slots__ = ("request", "event", "decision")

    def __init__(self, request: PermissionRequest) -> None:
        self.request = request
        self.event: threading.Event = threading.Event()
        self.decision: PermissionDecision | None = None


class PendingApprovalRegistry:
    """Process-wide store for non-interactive approval requests.

    Used by the gateway/API path when no TUI handler is connected.
    The gateway's ``/approvals`` REST endpoint reads ``list_pending()`` and
    calls ``resolve()`` to unblock the waiting tool call.

    This class is thread-safe.

    Threading contract
    ------------------
    :meth:`wait` is a **synchronous blocking call** (``threading.Event.wait``).
    It is safe to call from a worker thread (e.g. inside ``anyio.to_thread.run_sync``).
    Do **not** call it directly from an async context; use :meth:`wait_async` instead.

    :meth:`wait_async` offloads the blocking wait to an anyio worker thread via
    ``anyio.to_thread.run_sync``, releasing the event loop while waiting.

    Both :meth:`wait` and :meth:`wait_async` auto-clean up the entry on timeout
    so that a never-answered request cannot leak memory or pin a thread slot.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, _PendingEntry] = {}

    # ── Public API (stable; consumed by the gateway) ──

    def create(self, request: PermissionRequest) -> str:
        """Store *request* and return its ``request_id``.

        A :class:`threading.Event` is created for each entry so that
        :meth:`wait` can block until :meth:`resolve` is called.
        """
        entry = _PendingEntry(request)
        with self._lock:
            self._entries[request.request_id] = entry
        return request.request_id

    def list_pending(self) -> list[dict[str, Any]]:
        """Return all unresolved pending requests as serialisable dicts.

        Each dict contains:
            ``request_id``, ``operation``, ``tool``, ``target``,
            ``reason``, ``policy_summary``, and ``session_id`` when bound.
        """
        with self._lock:
            items: list[dict[str, Any]] = []
            for e in self._entries.values():
                if e.event.is_set():
                    continue
                item: dict[str, Any] = {
                    "request_id": e.request.request_id,
                    "operation": e.request.operation,
                    "tool": e.request.tool,
                    "target": e.request.target,
                    "reason": e.request.reason,
                    "policy_summary": e.request.policy_summary,
                }
                if e.request.session_id is not None:
                    item["session_id"] = e.request.session_id
                items.append(item)
            return items

    def get_session_id(self, request_id: str) -> str | None:
        """Return the originating ``session_id`` for *request_id*, or ``None``."""
        with self._lock:
            entry = self._entries.get(request_id)
        if entry is None:
            return None
        return entry.request.session_id

    def resolve(self, request_id: str, decision: PermissionDecision) -> bool:
        """Record *decision* and unblock any thread waiting on *request_id*.

        The first decision stands, so a late approval can't undo a denial.

        Returns ``True`` if this call decided the request, ``False`` if *request_id*
        is unknown or already decided.
        """
        with self._lock:
            entry = self._entries.get(request_id)
            if entry is None or entry.decision is not None:
                return False
            entry.decision = decision
        entry.event.set()
        return True

    def pending_for(self, session_id: str) -> list[str]:
        """Return the ids of the requests in *session_id* that nobody has decided yet."""
        with self._lock:
            return [
                request_id
                for request_id, entry in self._entries.items()
                if entry.request.session_id == session_id and entry.decision is None
            ]

    def deny_session(self, session_id: str, rationale: str) -> None:
        """Deny every waiting request in *session_id*, which releases the turn behind it."""
        for request_id in self.pending_for(session_id):
            self.resolve(request_id, PermissionDecision(action="deny", rationale=rationale))

    def wait(self, request_id: str, timeout: float) -> PermissionDecision:
        """Block until *request_id* is resolved or *timeout* seconds pass.

        This is a **synchronous blocking call**. Run it from a worker thread,
        never directly from an async context.  Use :meth:`wait_async` instead
        when calling from a coroutine.

        On timeout the pending entry is **removed** (auto-cleanup) and a deny
        decision with rationale ``"approval timed out"`` is returned, so the
        tool can distinguish a timeout from an explicit user deny.

        On a successful signal the entry is **not** removed here. Callers must
        call :meth:`_cleanup` after consuming the decision (``RegistryApprover``
        does this immediately after ``wait`` returns).

        Args:
            request_id: ID previously returned by :meth:`create`.
            timeout:    Maximum seconds to wait.

        Returns:
            The :class:`~hachi.core.security.PermissionDecision` recorded by
            :meth:`resolve`, or a synthetic deny on timeout / unknown ID.
        """
        with self._lock:
            entry = self._entries.get(request_id)
        if entry is None:
            return PermissionDecision(action="deny", rationale="unknown request_id")
        if not entry.event.wait(timeout=timeout):
            # Deny through resolve(), so an answer that arrives right now either counts
            # in full or is reported to its sender as too late.
            self.resolve(request_id, PermissionDecision("deny", "approval timed out"))
            # Auto-cleanup on timeout so the entry does not leak.
            self._cleanup(request_id)
        decision = entry.decision
        assert decision is not None  # event is set only after assignment
        return decision

    async def wait_async(self, request_id: str, timeout: float) -> PermissionDecision:
        """Async variant of :meth:`wait`, safe to call from a coroutine.

        Offloads the blocking ``threading.Event.wait`` to an anyio worker thread
        via ``anyio.to_thread.run_sync``, releasing the event loop while waiting.
        This prevents the approval wait from ever stalling the asyncio scheduler,
        even if many concurrent approvals are pending simultaneously.

        The timeout and auto-cleanup behavior are identical to :meth:`wait`.

        Args:
            request_id: ID previously returned by :meth:`create`.
            timeout:    Maximum seconds to wait.

        Returns:
            The :class:`~hachi.core.security.PermissionDecision` recorded by
            :meth:`resolve`, or a synthetic deny on timeout / unknown ID.
        """
        return await anyio.to_thread.run_sync(
            lambda: self.wait(request_id, timeout),
            abandon_on_cancel=True,
        )

    def _cleanup(self, request_id: str) -> None:
        """Remove a resolved or timed-out entry from the registry.

        Called internally after :meth:`wait` / :meth:`wait_async` return, and
        automatically on timeout so entries cannot accumulate indefinitely.
        """
        with self._lock:
            self._entries.pop(request_id, None)


# ── Module-level singleton ──

_registry: PendingApprovalRegistry | None = None
_registry_lock = threading.Lock()


def get_approval_registry() -> PendingApprovalRegistry:
    """Return the process-wide :class:`PendingApprovalRegistry` singleton."""
    global _registry
    if _registry is None:
        with _registry_lock:
            if _registry is None:
                _registry = PendingApprovalRegistry()
    return _registry


# ==========================================
# Concrete Approvers
# ==========================================


def action_request(action: str, summary: str, detail: str = "") -> PermissionRequest:
    """Build the request that asks a person to approve a destructive action.

    Args:
        action: Canonical action name, such as ``"send_email"``.
        summary: What would happen, in one line.
        detail: More context for the person who decides.
    """
    return PermissionRequest(
        request_id=uuid.uuid4().hex,
        operation="action",
        tool=action,
        target=summary,
        reason=detail or summary,
        policy_summary=f"action:{action}",
    )


class PolicyApprover:
    """Tier-only approver used when no human approver is connected.

    - ``unrestricted`` tier  → auto-approve, unless one of the user's switches covers it.
    - ``guided`` / ``sandbox`` → deny with an actionable message.
    """

    def __init__(self, tier: str, ask_before: AskBeforePolicy | None = None) -> None:
        """Create an approver that decides without a person.

        Args:
            tier: The active permission tier (``"unrestricted"``, ``"guided"``,
                  ``"sandbox"``).
            ask_before: The user's switches for what needs approval in every tier.
        """
        self._tier = tier
        self._ask_before = ask_before or NO_SWITCHES

    def allows(self, action: str) -> bool:
        """Return whether *action* needs no approval."""
        if action == SPEND_ACTION:  # No tier covers the cost cap that the user set.
            return False
        return self._tier == "unrestricted" and self._ask_before.action_concern(action) is None

    def is_final(self, action: str) -> bool:
        """Return whether no person can change the verdict on *action*."""
        return self.allows(action) or (self._tier == "sandbox" and action != SPEND_ACTION)

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Return ``(True, ...)`` only for an action that needs no approval.

        Args:
            action:  Canonical action name.
            summary: Human-readable action summary.
            detail:  Optional extended context.
        """
        if self.allows(action):
            return (True, "auto-approved (unrestricted tier)")
        if action == SPEND_ACTION:
            return (False, "nobody can be asked here to go on")
        concern = self._ask_before.action_concern(action)
        if concern is not None:
            return (False, f"{concern} Nobody could be asked.")
        return (
            False,
            f"{NEEDS_A_PERSON}, or set tier=unrestricted in {permissions_hint()}.",
        )


class HandlerApprover:
    """TUI-path approver: delegates to an in-process callable.

    Builds a :class:`~hachi.core.security.PermissionRequest`, emits
    ``permission.requested`` / ``permission.decided`` events, then calls
    *handler* and maps the decision to a ``(bool, str)`` pair.
    """

    def __init__(
        self,
        handler: Callable[[PermissionRequest], PermissionDecision],
        emit: Callable[[str, dict[str, Any]], None],
    ) -> None:
        """Create an approver that asks the user through an in-process handler.

        Args:
            handler: Callable that presents the request to the user (e.g. TUI modal)
                     and returns a :class:`~hachi.core.security.PermissionDecision`.
            emit:    Event emitter accepting ``(event_name, payload_dict)``.
        """
        self._handler = handler
        self._emit = emit

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Call the TUI handler and return ``(approved, reason)``.

        Args:
            action:  Canonical action name.
            summary: Human-readable action summary.
            detail:  Optional extended context.
        """
        request = PermissionRequest(
            request_id=uuid.uuid4().hex,
            operation="action",
            tool=action,
            target=summary,
            reason=detail or summary,
            policy_summary=f"action:{action}",
        )

        self._emit(
            "permission.requested",
            {
                "request_id": request.request_id,
                "operation": request.operation,
                "tool": request.tool,
                "target": request.target,
                "reason": request.reason,
                "policy_summary": request.policy_summary,
            },
        )

        try:
            decision = self._handler(request)
        except Exception as exc:
            decision = PermissionDecision(action="deny", rationale=f"handler error: {exc}")

        self._emit(
            "permission.decided",
            {
                "request_id": request.request_id,
                "operation": request.operation,
                "tool": request.tool,
                "target": request.target,
                "decision": decision.action,
                "reason": decision.rationale or summary,
            },
        )

        if decision.action in ("approve", "allow_once"):
            return (True, decision.rationale or "approved")
        return (False, decision.rationale or "denied by operator")


class RegistryApprover:
    """Gateway/channel-path approver: parks the request in the registry and blocks.

    Creates a :class:`~hachi.core.security.PermissionRequest`, stores it
    in the :class:`PendingApprovalRegistry`, emits ``permission.requested``, then
    blocks on :meth:`~PendingApprovalRegistry.wait` until the gateway endpoint calls
    :meth:`~PendingApprovalRegistry.resolve` or the timeout expires.

    Threading contract
    ------------------
    :meth:`require` is **synchronous-blocking**. It must only be called from a
    worker thread (never directly from the asyncio event loop).  The FastAPI gateway
    routes all agent turns through ``anyio.to_thread.run_sync``, satisfying this
    constraint today.

    :meth:`require_async` is the **async-safe** alternative.  It drives the same
    registry flow but awaits :meth:`~PendingApprovalRegistry.wait_async`, which
    offloads the blocking event wait to an anyio worker thread without stalling the
    event loop.  Prefer ``require_async`` in any new async call-site.

    Both methods share identical timeout and cleanup behavior: a timed-out request
    is auto-denied and removed from the registry so it cannot leak.
    """

    def __init__(
        self,
        registry: PendingApprovalRegistry,
        emit: Callable[[str, dict[str, Any]], None],
        timeout: float = 180.0,
        session_id: str | None = None,
    ) -> None:
        """Create an approver that parks requests in the registry until answered.

        Args:
            registry: The process-wide :class:`PendingApprovalRegistry`.
            emit:     Event emitter accepting ``(event_name, payload_dict)``.
            timeout:  Seconds to wait before treating the request as timed-out deny.
            session_id: Originating gateway session ID used for ownership checks.
        """
        self._registry = registry
        self._emit = emit
        self._timeout = timeout
        self._session_id = session_id

    # ── One request at a time ──

    def park(self, request: PermissionRequest) -> None:
        """Store *request* under this session, then announce it with ``permission.requested``."""
        request_id = self._registry.create(replace(request, session_id=self._session_id))
        payload: dict[str, Any] = {
            "request_id": request_id,
            "operation": request.operation,
            "tool": request.tool,
            "target": request.target,
            "reason": request.reason,
            "policy_summary": request.policy_summary,
        }
        if self._session_id is not None:
            payload["session_id"] = self._session_id
        self._emit("permission.requested", payload)

    def settle(self, request: PermissionRequest) -> PermissionDecision:
        """Block until the parked *request* is decided or times out, and announce the decision."""
        decision = self._registry.wait(request.request_id, self._timeout)
        # _cleanup is called by wait() on timeout; call it here on the normal path.
        self._registry._cleanup(request.request_id)
        self._emit_decided(request, decision)
        return decision

    def withdraw(self, request: PermissionRequest, rationale: str) -> None:
        """Deny *request* if nobody has decided it yet."""
        self._registry.resolve(request.request_id, PermissionDecision("deny", rationale))

    # ── Internal helpers ──

    def _emit_decided(self, request: PermissionRequest, decision: PermissionDecision) -> None:
        """Emit the ``permission.decided`` event after a decision is known."""
        self._emit(
            "permission.decided",
            {
                "request_id": request.request_id,
                "operation": request.operation,
                "tool": request.tool,
                "target": request.target,
                "decision": decision.action,
                "reason": decision.rationale,
            },
        )

    def _decision_to_result(self, decision: PermissionDecision) -> tuple[bool, str]:
        """Convert a :class:`PermissionDecision` to the ``(approved, reason)`` tuple."""
        if decision.action in ("approve", "allow_once"):
            return (True, decision.rationale or "approved")
        return (False, decision.rationale or "denied")

    # ── Public API ──

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Park the request and **block** synchronously until resolved or timed out.

        **Call only from a worker thread**, never from an async context.
        Use :meth:`require_async` instead when awaiting from a coroutine.

        Args:
            action:  Canonical action name.
            summary: Human-readable action summary.
            detail:  Optional extended context.

        Returns:
            ``(True, reason)`` if approved; ``(False, reason)`` if denied or timed out.
        """
        request = action_request(action, summary, detail)
        self.park(request)
        return self._decision_to_result(self.settle(request))

    async def require_async(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Park the request and **await** resolution without blocking the event loop.

        Async-safe alternative to :meth:`require`.  Offloads the blocking
        ``threading.Event.wait`` to an anyio worker thread via
        :meth:`~PendingApprovalRegistry.wait_async`, so the event loop remains
        free to handle other requests while waiting.

        Args:
            action:  Canonical action name.
            summary: Human-readable action summary.
            detail:  Optional extended context.

        Returns:
            ``(True, reason)`` if approved; ``(False, reason)`` if denied or timed out.
        """
        request = action_request(action, summary, detail)
        self.park(request)
        decision = await self._registry.wait_async(request.request_id, self._timeout)
        # _cleanup is called by wait_async() on timeout; call it here on the normal path.
        self._registry._cleanup(request.request_id)
        self._emit_decided(request, decision)
        return self._decision_to_result(decision)
