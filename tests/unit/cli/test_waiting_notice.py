"""The notices that ``hachi run`` shows while it waits (BB-356, BB-421)."""

from __future__ import annotations

import queue

from hachi.cli.waiting_notice import WaitingNotice
from hachi.core.events import (
    MCP_SERVER_FAILED,
    MCP_SERVER_READY,
    MCP_SERVER_STARTING,
    TEXT_STREAM,
    THINKING,
)

SOON = 0.01
NEVER = 3600.0


def test_long_silence_is_announced_again_and_again() -> None:
    """BB-1408: ``hachi run`` showed nothing for three minutes."""
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, first_after=SOON, repeat_every=SOON) as notice:
        notice.on_event(THINKING, {"iteration": 1})
        lines = [said.get(timeout=30), said.get(timeout=30)]

    assert all("waiting for the model" in line and "Ctrl+C" in line for line in lines)


def test_model_that_answers_in_time_is_not_announced() -> None:
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, first_after=NEVER) as notice:
        notice.on_event(THINKING, {"iteration": 1})
        notice.on_event(TEXT_STREAM, {"text": "Hello"})

    assert said.empty()


def test_no_notice_before_the_model_is_asked() -> None:
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, first_after=0.0, repeat_every=0.0):
        pass

    assert said.empty()


def test_a_slow_mcp_server_is_named_and_so_is_its_failure() -> None:
    """BB-421: ``hachi run`` waited 38 seconds for a silent server and didn't say so."""
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, server_after=SOON, repeat_every=NEVER) as notice:
        notice.on_event(MCP_SERVER_STARTING, {"server": "mute"})
        waiting = said.get(timeout=30)
        notice.on_event(MCP_SERVER_FAILED, {"server": "mute", "reason": "startup failed"})
        given_up = said.get(timeout=30)

    assert "waiting for the MCP server 'mute' to start" in waiting
    assert "goes on without the MCP server 'mute': startup failed" in given_up
    assert said.empty()


def test_only_the_servers_that_are_still_starting_are_named() -> None:
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, server_after=1.0, repeat_every=NEVER) as notice:
        for name in ("quick", "mute", "slow"):
            notice.on_event(MCP_SERVER_STARTING, {"server": name})
        notice.on_event(MCP_SERVER_READY, {"server": "quick", "tool_count": 3})
        waiting = said.get(timeout=30)

    assert "the MCP servers 'mute' and 'slow' to start" in waiting


def test_servers_that_start_or_fail_in_time_are_not_announced() -> None:
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, server_after=NEVER) as notice:
        notice.on_event(MCP_SERVER_STARTING, {"server": "quick"})
        notice.on_event(MCP_SERVER_STARTING, {"server": "broken"})
        notice.on_event(MCP_SERVER_READY, {"server": "quick", "tool_count": 3})
        notice.on_event(MCP_SERVER_FAILED, {"server": "broken", "reason": "startup failed"})
        notice.on_event(MCP_SERVER_FAILED, {"server": "off", "reason": "disabled by operator"})

    assert said.empty()


def test_a_server_that_fails_at_once_is_named_with_its_cause() -> None:
    said: queue.Queue[str] = queue.Queue()

    with WaitingNotice(said.put, server_after=NEVER) as notice:
        notice.on_event(MCP_SERVER_STARTING, {"server": "shop"})
        notice.on_event(MCP_SERVER_FAILED, {"server": "shop", "reason": "It needs a cwd."})

    assert said.get(timeout=30) == "Hachi goes on without the MCP server 'shop': It needs a cwd."
