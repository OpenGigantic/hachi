"""EventBus-backed async wake signal for gateway SSE streams.

Replaces fixed 50 ms polling tasks with push notifications from the process-wide
``EventBus``, waking awaiting streams immediately when new runtime events publish
while still bounding wait duration by an explicit timeout.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from hachi.core.events import EventBus
from hachi.gateway.shared_services import ProcessSharedServices

if TYPE_CHECKING:
    from hachi.core.events import RuntimeEvent


def _resolve_event_bus() -> EventBus | None:
    """Return the active process-shared EventBus, or None when not initialized."""
    shared = ProcessSharedServices.instance()
    if shared is None:
        return None
    bus = getattr(shared, "event_bus", None)
    if isinstance(bus, EventBus):
        return bus
    return None


class EventBusWakeSignal:
    """Bridge synchronous EventBus publishes into an ``asyncio.Event`` wake signal."""

    def __init__(self, *, session_id: str | None = None, name: str = "sse-stream-wake") -> None:
        """Subscribe to the process EventBus, if active, for the running event loop."""
        self._session_id = session_id
        self._loop = asyncio.get_running_loop()
        self._event = asyncio.Event()
        self._bus: EventBus | None = _resolve_event_bus()
        self._subscription: Any = None
        if self._bus is not None:
            self._subscription = self._bus.subscribe(
                "*",
                self._on_runtime_event,
                mode="sync",
                name=name,
            )

    @property
    def subscribed(self) -> bool:
        """Return True when backed by a live EventBus subscription."""
        return self._subscription is not None

    def _on_runtime_event(self, event: RuntimeEvent) -> None:
        """Wake the awaiting stream when an event could affect its session."""
        if self._session_id is not None and isinstance(event.payload, dict):
            event_sid = event.payload.get("session_id")
            if isinstance(event_sid, str) and event_sid and event_sid != self._session_id:
                return
        self.signal()

    def signal(self) -> None:
        """Wake any coroutine awaiting this signal from any thread."""
        try:
            if self._loop.is_closed():
                return
            self._loop.call_soon_threadsafe(self._event.set)
        except RuntimeError:
            return

    def reset(self) -> None:
        """Clear pending wake state before reading from the event buffer."""
        self._event.clear()

    async def wait(self, max_wait: float) -> bool:
        """Wait up to *max_wait* seconds for a wake signal.

        Returns:
            ``True`` when woken by an event or ``signal()``, ``False`` when *max_wait*
            elapses (or when *max_wait* is non-positive and no wake is pending).
        """
        if max_wait <= 0.0:
            return self._event.is_set()
        try:
            await asyncio.wait_for(self._event.wait(), timeout=max_wait)
        except TimeoutError:
            return False
        return True

    def close(self) -> None:
        """Unsubscribe from the EventBus so finished streams leave no listeners."""
        if self._bus is not None and self._subscription is not None:
            self._bus.unsubscribe(self._subscription)
        self._subscription = None
        self._bus = None
