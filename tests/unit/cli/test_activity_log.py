"""Tests for the activity lines that `hachi serve` prints."""

from __future__ import annotations

import logging
import re
from io import StringIO

import pytest
from rich.console import Console

from hachi.cli.activity_log import ActivityLog


def _lines(buf: StringIO) -> list[str]:
    """The printed lines without their time."""
    return [re.sub(r"^ {2}\d\d:\d\d:\d\d {2}", "", line) for line in buf.getvalue().splitlines()]


def test_a_turn_reads_as_a_few_short_lines_without_what_was_written() -> None:
    buf = StringIO()
    log = ActivityLog(Console(file=buf, width=100))
    turn = {"turn_id": "t1", "session_id": "s1"}

    log.on_event("session.chat.started", {**turn, "prompt_preview": "my private question"})
    log.on_event("thinking.step", {"iteration": 1})
    log.on_event("tool.call.started", {"name": "web_search", "input": {"q": "private"}})
    log.on_event("tool_call", {"name": "web_search", "input": {"q": "private"}})
    log.on_event("text.stream.delta", {"text": "private answer"})
    log.on_event("session.chat.completed", {**turn, "response_preview": "private answer"})

    lines = _lines(buf)
    assert lines[:2] == ["› Message received", "· Using web search"]
    assert re.fullmatch(r"✓ Replied in \d+\.\ds", lines[2])
    assert len(lines) == 3
    assert "private" not in buf.getvalue()


def test_log_records_get_one_line_and_repeats_are_held_back() -> None:
    buf = StringIO()
    logger = logging.getLogger("hachi.test_activity")
    logger.setLevel(logging.INFO)
    with ActivityLog(Console(file=buf, width=60)):
        for i in range(5):
            logger.error("Could not load %s\nTraceback: %s", i, "x" * 200)
        logger.warning("only for the log file")
        logger.info("getting part %s", 1, extra={"activity": "Getting ready"})
        logger.info("getting part %s", 2, extra={"activity": "Getting ready"})
    logger.error("after closing")

    assert _lines(buf) == ["✗ Could not load 0", "· Getting ready"]


def test_a_long_line_is_cut_to_the_terminal_width_and_markup_is_plain_text() -> None:
    buf = StringIO()
    log = ActivityLog(Console(file=buf, width=70))
    log.on_event("mcp.server.failed", {"server": "[bold]files[/bold]\n" + "x" * 100})

    assert len(buf.getvalue().splitlines()) == 1
    assert len(buf.getvalue().rstrip("\n")) <= 70
    assert "[bold]files[/bold]" in buf.getvalue()


def test_repeated_calls_to_one_tool_share_a_line() -> None:
    buf = StringIO()
    log = ActivityLog(Console(file=buf, width=100))
    for tool in ("web_search", "web_search", "read_file", "web_search"):
        log.on_event("tool.call.started", {"name": tool})

    assert _lines(buf) == ["· Using web search", "· Using read file", "· Using web search"]


def test_every_message_that_fails_says_so_again() -> None:
    buf = StringIO()
    logger = logging.getLogger("hachi.test_activity")
    with ActivityLog(Console(file=buf, width=100)) as log:
        for turn in ("t1", "t2"):
            log.on_event("session.chat.started", {"turn_id": turn})
            logger.error("Model error: %s", "bad key")

    assert _lines(buf) == ["› Message received", "✗ Model error: bad key"] * 2


@pytest.mark.parametrize(
    ("event", "reply", "line"),
    [
        ("session_cancelled", "[CANCELLED]", "■ Stopped by you"),
        ("budget_exceeded", "[BUDGET LIMIT REACHED] $1 used", "! Stopped: $1 used"),
    ],
)
def test_a_stopped_turn_is_not_reported_as_answered(event: str, reply: str, line: str) -> None:
    from hachi.core import events

    name = {
        "session_cancelled": events.SESSION_CANCELLED,
        "budget_exceeded": events.BUDGET_EXCEEDED,
    }[event]
    buf = StringIO()
    log = ActivityLog(Console(file=buf, width=100))
    log.on_event("session.chat.started", {"turn_id": "t1"})
    log.on_event(name, {"reason": "$1 used"})
    log.on_event("session.chat.completed", {"turn_id": "t1", "response_preview": reply})

    assert _lines(buf) == ["› Message received", line]


def test_a_cost_cap_that_cannot_work_gets_a_line() -> None:
    """BB-1402: a dollar cap did nothing for an unpriced model, and nothing said so."""
    buf = StringIO()
    ActivityLog(Console(file=buf, width=80)).on_event("budget.unenforced", {"message": "long"})

    assert _lines(buf) == ["! This model has no known price: set a token cap, not a cost cap"]


def test_a_server_the_user_turned_off_is_not_a_failure() -> None:
    buf = StringIO()
    log = ActivityLog(Console(file=buf, width=100))
    for reason in ("disabled by operator", "filesystem MCP disabled by permissions"):
        log.on_event("mcp.server.failed", {"server": "files", "reason": reason})
    log.on_event("mcp.server.failed", {"server": "notes", "reason": "startup failed"})

    assert _lines(buf) == ["! Could not connect to notes"]


def test_the_cause_of_a_failed_server_is_said_if_hachi_knows_it() -> None:
    buf = StringIO()
    log = ActivityLog(Console(file=buf, width=100))
    log.on_event("mcp.server.failed", {"server": "notes", "reason": "The server needs a cwd"})

    assert _lines(buf) == ["! Could not connect to notes: The server needs a cwd"]


def test_a_key_in_an_error_is_not_printed() -> None:
    buf = StringIO()
    key = "sk-ant-" + "a1B2" * 12
    with ActivityLog(Console(file=buf, width=200)):
        logging.getLogger("hachi.test_activity").error("Rejected key %s", key)

    assert "Rejected" in buf.getvalue()
    assert key not in buf.getvalue()


def test_a_wait_for_a_rate_limit_says_how_long() -> None:
    buf = StringIO()
    log = ActivityLog(Console(file=buf, width=100))

    log.on_event("llm.retry", {"attempt": 1, "rate_limited": False, "wait_seconds": 1.0})
    log.on_event("llm.retry", {"attempt": 1, "rate_limited": True, "wait_seconds": 15.0})

    assert _lines(buf) == [
        "! The model did not answer, trying again",
        "! The model provider gets too many requests from you, trying again in 15 seconds",
    ]
