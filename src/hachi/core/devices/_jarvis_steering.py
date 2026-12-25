"""Inline Jarvis conversational narration and live wake-word steering coordinator.

Coordinates occasional spoken status updates (throttled so Jarvis speaks like a
calm companion rather than chattering on every micro-click) with mid-run
wake-word steering ("Jarvis, ...") from :class:`AppleSpeechListener`.
Keeps voice I/O strictly decoupled from :class:`DesktopVisionSession`.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

from hachi.core.devices._piper_speech import (
    JarvisVoiceCompanion,
    format_steering_directive,
)
from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

    from hachi.core.devices._apple_speech import (
        AppleOrbState,
        AppleSpeechEvent,
        AppleSpeechListener,
    )

logger = logging.getLogger(__name__)

_DEFAULT_STEERING_ACK = "Right away, sir. Adjusting course."


@dataclass(frozen=True, slots=True)
class JarvisNarrationPolicy:
    """Pacing policy so Jarvis speaks occasionally at meaningful milestones."""

    min_interval_seconds: float = 4.5
    max_spoken_chars: int = 160
    acknowledge_steering: bool = True


class JarvisSteeringCoordinator:
    """Pairs non-blocking Jarvis narration with live wake-word task steering.

    - Echo-gates the Swabble speech listener during Jarvis playback so Jarvis
      never triggers his own wake word.
    - Handles ``wake`` events with immediate barge-in and orb feedback.
    - Converts finalized spoken user instructions into a steering directive
      that the agent loop injects before its next reasoning turn.
    """

    def __init__(
        self,
        *,
        companion: JarvisVoiceCompanion | None = None,
        listener: AppleSpeechListener | None = None,
        on_overlay_state: Callable[[AppleOrbState, str], None] | None = None,
        policy: JarvisNarrationPolicy | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._companion = companion
        self._listener = listener
        self._on_overlay_state = on_overlay_state
        self._policy = policy or JarvisNarrationPolicy()
        self._clock = clock or time.monotonic
        self._last_narration_ts: float = -1e9
        self._steering_count = 0
        self._closed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def steering_count(self) -> int:
        """Return how many live voice steering directives were received."""
        return self._steering_count

    def handle_companion_state(self, state: AppleOrbState, caption: str) -> None:
        """Propagate Jarvis speaking/idle transitions to both orb and speech echo gate."""
        self._emit_overlay(state, caption)
        if self._listener is not None:
            try:
                self._listener.set_state(state, caption=caption)
            except (HachiError, OSError):
                logger.debug("Could not sync echo-gate state to AppleSpeechListener", exc_info=True)

    def narrate_milestone(
        self,
        text: str,
        *,
        caption: str | None = None,
        priority: bool = False,
    ) -> bool:
        """Speak an occasional inline Jarvis update respecting cooldown pacing."""
        cleaned = " ".join(text.split()).strip()
        if not cleaned or self._closed or self._companion is None:
            return False
        now = self._clock()
        if not priority and (now - self._last_narration_ts) < self._policy.min_interval_seconds:
            return False
        trimmed = cleaned[: self._policy.max_spoken_chars]
        queued = self._companion.speak_inline(trimmed, caption=(caption or trimmed)[:72])
        if queued:
            self._last_narration_ts = now
        return queued

    def poll_steering(self, *, max_events: int = 16, poll_timeout: float = 0.005) -> str:
        """Drain live Swabble events without blocking and return any steering directive."""
        if self._closed or self._listener is None:
            return ""
        finals: list[str] = []
        for _ in range(max_events):
            event = self._read_one(poll_timeout)
            if event is None:
                break
            self._handle_speech_event(event, finals)
        if not finals:
            return ""
        self._steering_count += len(finals)
        directive = format_steering_directive(finals)
        if self._policy.acknowledge_steering:
            self.narrate_milestone(
                _DEFAULT_STEERING_ACK,
                caption=f"Steered: {finals[-1][:56]}",
                priority=True,
            )
        return directive

    def close(self, *, drain: bool = False) -> None:
        """Cleanly shut down the listener and voice companion."""
        if self._closed:
            return
        self._closed = True
        if self._listener is not None:
            try:
                self._listener.close()
            except (HachiError, OSError):
                logger.debug("AppleSpeechListener close raised", exc_info=True)
        if self._companion is not None:
            self._companion.close(drain=drain)

    def _read_one(self, timeout: float) -> AppleSpeechEvent | None:
        if self._listener is None:
            return None
        try:
            return self._listener.read_event(timeout=timeout)
        except (HachiError, OSError):
            logger.debug("AppleSpeechListener poll failed", exc_info=True)
            return None

    def _handle_speech_event(self, event: AppleSpeechEvent, finals: list[str]) -> None:
        if event.event == "wake":
            if self._companion is not None:
                self._companion.barge_in()
            self._emit_overlay("heard", (event.text or "Listening to you...")[:72])
        elif event.event == "partial" and event.text:
            self._emit_overlay("heard", event.text[:72])
        elif event.event == "final" and event.text and event.text.strip():
            text = event.text.strip()
            finals.append(text)
            self._emit_overlay("thinking", f"Steered: {text[:64]}")

    def _emit_overlay(self, state: AppleOrbState, caption: str) -> None:
        if self._on_overlay_state is None:
            return
        try:
            self._on_overlay_state(state, caption)
        except (HachiError, OSError, RuntimeError):
            logger.debug("Overlay state callback raised", exc_info=True)
