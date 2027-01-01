"""The short activity lines that ``hachi serve`` prints while the web UI is in use."""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Mapping
from types import TracebackType
from typing import Any

from rich.console import Console
from rich.text import Text

from hachi.core.events import (
    BUDGET_EXCEEDED,
    BUDGET_UNENFORCED,
    LLM_RETRY,
    MCP_SERVER_FAILED,
    MCP_SERVER_READY,
    SESSION_CANCELLED,
    SESSION_CHAT_COMPLETED,
    SESSION_CHAT_STARTED,
    SUBAGENT_COMPLETED,
    SUBAGENT_STARTED,
    TOOL_CALL_STARTED,
)
from hachi.core.security import redact_secrets

_REPEAT_SECONDS = 60.0

# How the loop's reply to a turn starts when the turn was stopped, not answered.
_STOPPED_REPLIES = ("[CANCELLED]", "[BUDGET LIMIT REACHED]")

# Why a server didn't start when the user chose that.
TURNED_OFF = ("disabled by operator", "filesystem MCP disabled by permissions")
# The reason of a server that failed without a known cause.
NO_REASON = "startup failed"

_Describe = Callable[[dict[str, Any]], str]


def _describe_failed_server(payload: Mapping[str, Any]) -> str:
    reason = payload.get("reason", NO_REASON)
    return f"Could not connect to {payload.get('server')}" + (
        "" if reason == NO_REASON else f": {reason}"
    )


def _describe_retry(payload: Mapping[str, Any]) -> str:
    if not payload.get("rate_limited"):
        return "The model did not answer, trying again"
    return (
        "The model provider gets too many requests from you, trying again in "
        f"{payload['wait_seconds']:.0f} seconds"
    )


# The symbol, its color, and the sentence for each event worth a line. Lines name
# what happened, never what the user or a tool wrote.
_LINES: dict[str, tuple[str, str, _Describe]] = {
    SESSION_CHAT_STARTED: ("\u203a", "cyan", lambda _: "Message received"),
    TOOL_CALL_STARTED: ("·", "dim", lambda p: f"Using {_words(p.get('name'))}"),
    SUBAGENT_STARTED: ("·", "dim", lambda p: f"Handed a task to the {_words(p.get('role'))}"),
    SUBAGENT_COMPLETED: ("·", "dim", lambda p: f"The {_words(p.get('role'))} finished"),
    SESSION_CANCELLED: ("■", "yellow", lambda _: "Stopped by you"),
    BUDGET_EXCEEDED: ("!", "yellow", lambda p: f"Stopped: {p.get('reason')}"),
    BUDGET_UNENFORCED: (
        "!",
        "yellow",
        lambda _: "This model has no known price: set a token cap, not a cost cap",
    ),
    LLM_RETRY: ("!", "yellow", _describe_retry),
    MCP_SERVER_READY: ("✓", "green", lambda p: f"Connected to {p.get('server')}"),
    MCP_SERVER_FAILED: ("!", "yellow", _describe_failed_server),
}


def _words(name: object) -> str:
    return str(name).replace("_", " ")


class ActivityLog(logging.Handler):
    """Prints one line per thing Hachi does, and one per error it logs.

    While it is open, errors that reach the root logger get a short line here.
    Their full text belongs in the log file, which the caller sets up.
    A quieter record gets a line only when it carries one in its ``activity`` field.
    """

    def __init__(self, console: Console) -> None:
        super().__init__(logging.INFO)
        self._console = console
        self._started: dict[str, float] = {}
        self._reported: dict[tuple[str, str], float] = {}
        self._last_tool = ""
        self._state_lock = threading.Lock()

    def __enter__(self) -> ActivityLog:
        logging.getLogger().addHandler(self)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        logging.getLogger().removeHandler(self)

    def on_event(self, name: str, payload: dict[str, Any]) -> None:
        """Print the line for a runtime event, unless it is minor or repeats the last tool."""
        if name == MCP_SERVER_FAILED and payload.get("reason") in TURNED_OFF:
            return
        if name == SESSION_CHAT_STARTED:
            with self._state_lock:
                self._started[str(payload.get("turn_id"))] = time.monotonic()
                self._reported.clear()
                self._last_tool = ""
        if name == TOOL_CALL_STARTED:
            with self._state_lock:
                repeated = self._last_tool == str(payload.get("name"))
                self._last_tool = str(payload.get("name"))
            if repeated:
                return
        if name == SESSION_CHAT_COMPLETED:
            with self._state_lock:
                started = self._started.pop(str(payload.get("turn_id")), None)
            if str(payload.get("response_preview")).startswith(_STOPPED_REPLIES):
                return
            took = "" if started is None else f" in {time.monotonic() - started:.1f}s"
            self._line("✓", "green", f"Replied{took}")
        elif name in _LINES:
            symbol, style, describe = _LINES[name]
            self._line(symbol, style, describe(payload))

    def emit(self, record: logging.LogRecord) -> None:
        """Print a record's activity, or the first line of an error, without repeats."""
        note = getattr(record, "activity", None)
        if note is None and record.levelno < logging.ERROR:
            return
        key = (record.name, str(record.msg))
        now = time.monotonic()
        with self._state_lock:
            last = self._reported.get(key)
            if last is not None and now - last < _REPEAT_SECONDS:
                return
            self._reported[key] = now
        if note is not None:
            self._line("·", "dim", str(note))
            return
        message = redact_secrets(record.getMessage())[0].strip() or record.levelname
        self._line("✗", "red", message.splitlines()[0])

    def _line(self, symbol: str, style: str, message: str) -> None:
        line = Text("  ")
        line.append(time.strftime("%H:%M:%S"), style="dim")
        line.append(f"  {symbol} ", style=style)
        line.append(" ".join(message.split()))
        # A closed terminal must not end the turn that is being reported.
        with contextlib.suppress(OSError):
            self._console.print(line, no_wrap=True, overflow="ellipsis", highlight=False)
