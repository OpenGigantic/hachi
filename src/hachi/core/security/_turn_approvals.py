"""Ask the person behind a turn for approval, for as long as that turn runs.

A gateway session can run turns that nobody watches: a schedule, a resumed run, or an API
client without an approval screen. So a turn has nobody to ask unless whoever starts it
says otherwise with :func:`person_attached`. Sub-agents run their own loop without the
turn's approvals, so they are refused at once as well.
"""

from __future__ import annotations

import contextlib
import threading
import time
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from hachi.core.security._approvals import (
    ActionApprover,
    HandlerApprover,
    PolicyApprover,
    RegistryApprover,
    action_request,
    get_approval_registry,
)
from hachi.core.security._permissions import (
    InteractivePermissionGate,
    PermissionDecision,
    PermissionRequest,
    PermissionResult,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from hachi.core.security._permissions import PermissionGate

APPROVAL_TIMEOUT_SECONDS = 180.0
_TURN_ENDED = "the turn ended before anyone approved"

_person_attached: ContextVar[bool] = ContextVar("hachi.person_attached", default=False)
_OUTSIDE_A_TURN = "outside of a turn"
_active: ContextVar[TurnApprovals | str | None] = ContextVar(
    "hachi.turn_approvals", default=_OUTSIDE_A_TURN
)


@contextlib.contextmanager
def person_attached() -> Iterator[None]:
    """Mark the turns started in this block as watched by a person who can answer requests."""
    token = _person_attached.set(True)
    try:
        yield
    finally:
        _person_attached.reset(token)


class TurnApprovals:
    """The approval requests of one turn, which are all denied when the turn ends."""

    def __init__(self, approver: RegistryApprover) -> None:
        """Create the approvals of a turn.

        Args:
            approver: Parks each request for the session the turn belongs to.
        """
        self._approver = approver
        self._lock = threading.Lock()
        self._waiting: dict[str, PermissionRequest] = {}
        self._waiting_since = 0.0
        self._waited = 0.0
        self._ended = False

    def ask(self, request: PermissionRequest) -> PermissionDecision:
        """Park *request* and block until it is decided, times out, or the turn ends."""
        ended = PermissionDecision(action="deny", rationale=_TURN_ENDED)
        with self._lock:
            if self._ended:
                return ended
            if not self._waiting:
                self._waiting_since = time.monotonic()
            self._waiting[request.request_id] = request
        try:
            self._approver.park(request)
            if self._ended:  # end() ran before the request was parked, so it missed it.
                self._approver.withdraw(request, _TURN_ENDED)
            decision = self._approver.settle(request)
        finally:
            with self._lock:
                del self._waiting[request.request_id]
                if not self._waiting:
                    self._waited += time.monotonic() - self._waiting_since
        return ended if self._ended else decision

    def end(self) -> None:
        """Deny the requests that still wait, and every later one."""
        with self._lock:
            self._ended = True
            waiting = list(self._waiting.values())
        for request in waiting:
            self._approver.withdraw(request, _TURN_ENDED)

    def waited_seconds(self) -> float:
        """Return how long this turn has waited for a person so far."""
        with self._lock:
            current = time.monotonic() - self._waiting_since if self._waiting else 0.0
            return self._waited + current


@contextlib.contextmanager
def tool_approvals(approvals: TurnApprovals | None) -> Iterator[None]:
    """Let the tool that runs in this block, on this thread, ask through *approvals*.

    None means nobody can answer, so the tool's requests are refused at once.
    """
    token = _active.set(approvals)
    try:
        yield
    finally:
        _active.reset(token)


class SessionApprover(RegistryApprover):
    """Ask through the turn that is running, and refuse when it has nobody to ask."""

    def __init__(
        self,
        emit: Callable[[str, dict[str, Any]], None],
        timeout: float,
        session_id: str,
        policy: PolicyApprover,
    ) -> None:
        """Create the approver of a gateway session.

        Args:
            emit: Receives the permission request and decision events.
            timeout: Seconds a request waits before it counts as denied.
            session_id: The gateway session that the requests belong to.
            policy: Decides what needs no approval, and when there is nobody to ask.
        """
        super().__init__(get_approval_registry(), emit, timeout, session_id)
        self._policy = policy

    def can_ask(self) -> bool:
        """Return whether the tool on this thread belongs to a turn with a person."""
        return isinstance(_active.get(), TurnApprovals)

    def decide(self, request: PermissionRequest) -> PermissionDecision:
        """Ask the person behind the running turn to decide *request*."""
        turn = _active.get()
        if not isinstance(turn, TurnApprovals):
            return PermissionDecision(action="deny", rationale="nobody can approve this turn")
        return turn.ask(request)

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        """Ask for a destructive action, as :class:`ActionApprover` describes."""
        if self._policy.allows(action):
            return self._policy.require(action, summary, detail)
        if not self.can_ask():
            state = _active.get()
            if state is None or _person_attached.get():
                return self._policy.require(action, summary, detail)
            return super().require(action, summary, detail)
        decision = self.decide(action_request(action, summary, detail))
        approved = decision.action != "deny"
        return approved, decision.rationale or ("approved" if approved else "denied")

    @contextlib.contextmanager
    def turn(self) -> Iterator[TurnApprovals | None]:
        """Yield the approvals of a turn, or None when no person started it."""
        if not _person_attached.get():
            yield None
            return
        approvals = TurnApprovals(self)
        try:
            yield approvals
        finally:
            approvals.end()


class SwitchGate(InteractivePermissionGate):
    """Decide by the rules alone, and ask only about what a switch covers.

    The unrestricted tier gets this gate, so a switch that is on can't change the verdict on
    anything else.
    """

    def preview_path(self, path: str, operation: str) -> PermissionResult:
        """Return the verdict on *path*, which no approval changes."""
        return replace(self._base.check_path(path, operation), final=True)

    def check_command(
        self, command: str, cwd: str | None = None, concerns: Sequence[str] = ()
    ) -> PermissionResult:
        """Return the verdict of the rules, or ask about *concerns* if there are any."""
        if concerns:
            return super().check_command(command, cwd, concerns)
        return self._base.check_command(command)


def turn_approvals(
    approver: ActionApprover | None,
) -> contextlib.AbstractContextManager[TurnApprovals | None]:
    """Return the block a turn runs in, which yields its approvals if it can ask for any."""
    if isinstance(approver, SessionApprover):
        return approver.turn()
    return contextlib.nullcontext()


def build_session_permissions(
    gate: PermissionGate,
    emit: Callable[[str, dict[str, Any]], None],
    handler: Callable[[PermissionRequest], PermissionDecision] | None = None,
    session_id: str | None = None,
    timeout: float = APPROVAL_TIMEOUT_SECONDS,
) -> tuple[PermissionGate | InteractivePermissionGate, ActionApprover]:
    """Return the gate for a session's tools and the approver for its destructive actions.

    Args:
        gate: The rules from ``device-permissions.og``.
        emit: Receives the ``permission.requested`` and ``permission.decided`` events.
        handler: Decides requests in this process, instead of the approval registry.
        session_id: The gateway session, or None when no gateway client is connected.
        timeout: Seconds a request waits in the registry before it counts as denied.
    """
    if handler is not None:
        return InteractivePermissionGate(gate, handler, emit), HandlerApprover(handler, emit)
    switches = gate.ask_before
    asks = gate.tier == "guided" or (gate.tier == "unrestricted" and switches.is_on)
    if session_id is None or not asks:
        return gate, PolicyApprover(gate.tier, switches)
    policy = PolicyApprover(gate.tier, switches)
    approver = SessionApprover(emit, timeout, session_id, policy)
    asking_gate = InteractivePermissionGate if gate.tier == "guided" else SwitchGate
    # The registry approver announces each request, so the gate gets no emitter of its own.
    return asking_gate(gate, approver.decide, attended=approver.can_ask), approver
