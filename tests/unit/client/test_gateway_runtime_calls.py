"""Tests for the GatewayClient calls that adapt runtime, MCP, and toggle responses."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from hachi.client.gateway import GatewayClient
from hachi.client.models import McpServer, McpTool, ToolCallRow
from hachi.core.display import EMPTY_VALUE


def _serve(monkeypatch: pytest.MonkeyPatch, payload: object) -> list[httpx.Request]:
    """Answer every request with ``payload`` and return the requests the client sent."""
    sent: list[httpx.Request] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=payload, request=request)

    transport = httpx.MockTransport(_handle)
    real_client = httpx.Client

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)
    return sent


def _started(tool: str, timestamp: str | None, **payload: object) -> dict[str, Any]:
    return {
        "name": "tool.call.started",
        "payload": {"name": tool, **payload},
        "timestamp": timestamp,
    }


def _completed(tool: str, timestamp: str | None, **payload: object) -> dict[str, Any]:
    return {
        "name": "tool.call.completed",
        "payload": {"name": tool, **payload},
        "timestamp": timestamp,
    }


def _tool_calls(monkeypatch: pytest.MonkeyPatch, events: object) -> list[ToolCallRow]:
    _serve(monkeypatch, events)
    _, calls = GatewayClient("http://gateway.test").runtime_events()
    return calls


class TestRuntimeEventToolCalls:
    def test_a_started_and_completed_pair_becomes_one_row(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _tool_calls(
            monkeypatch,
            [
                _started("read_file", "2026-12-08T10:15:30Z", input={"path": "a.txt"}),
                {"name": "turn.completed", "payload": {}, "timestamp": "2026-12-08T10:15:31Z"},
                _completed("read_file", "2026-12-08T10:15:30.250Z", result_preview="12 lines"),
            ],
        )
        assert calls == [
            ToolCallRow(
                tool="read_file",
                inp="{'path': 'a.txt'}",
                out="12 lines",
                dur="250ms",
                ts="10:15:30",
            )
        ]

    def test_a_second_or_more_reads_in_seconds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = _tool_calls(
            monkeypatch,
            [
                _started("web_fetch", "2026-12-08T10:15:30+00:00", input="https://example.com"),
                _completed("web_fetch", "2026-12-08T10:15:32.46+00:00", detail="200 OK"),
            ],
        )
        assert [(c.out, c.dur) for c in calls] == [("200 OK", "2.5s")]

    def test_a_call_without_a_completion_shows_empty_output_and_duration(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _tool_calls(monkeypatch, [_started("bash", "2026-12-08T10:15:30Z")])
        assert calls == [
            ToolCallRow(
                tool="bash",
                inp="{'name': 'bash'}",
                out=EMPTY_VALUE,
                dur=EMPTY_VALUE,
                ts="10:15:30",
            )
        ]

    def test_each_call_to_a_tool_pairs_with_its_own_completion(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """BB-183: a completion goes to the earliest unpaired start of its tool."""
        calls = _tool_calls(
            monkeypatch,
            [
                _started("grep", "2026-12-08T10:00:00Z", input="a"),
                _completed("grep", "2026-12-08T10:00:00.100Z", result_preview="first"),
                _started("grep", "2026-12-08T10:00:01Z", input="b"),
                _completed("grep", "2026-12-08T10:00:01.300Z", result_preview="second"),
            ],
        )
        assert [(c.inp, c.out, c.dur) for c in calls] == [
            ("a", "first", "100ms"),
            ("b", "second", "300ms"),
        ]

    def test_overlapping_calls_to_a_tool_complete_in_start_order(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _tool_calls(
            monkeypatch,
            [
                _started("grep", "2026-12-08T10:00:00Z", input="a"),
                _started("grep", "2026-12-08T10:00:00.200Z", input="b"),
                _completed("grep", "2026-12-08T10:00:00.500Z", result_preview="first"),
                _started("bash", "2026-12-08T10:00:00.600Z", input="c"),
            ],
        )
        assert [(c.tool, c.inp, c.out, c.dur) for c in calls] == [
            ("grep", "a", "first", "500ms"),
            ("grep", "b", EMPTY_VALUE, EMPTY_VALUE),
            ("bash", "c", EMPTY_VALUE, EMPTY_VALUE),
        ]

    def test_a_completion_without_a_start_adds_no_row(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _tool_calls(
            monkeypatch,
            [
                _completed("grep", "2026-12-08T10:00:00Z", result_preview="orphan"),
                _started("grep", "2026-12-08T10:00:01Z", input="a"),
            ],
        )
        assert [(c.inp, c.out) for c in calls] == [("a", EMPTY_VALUE)]

    def test_a_completion_stamped_before_its_start_has_no_duration(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _tool_calls(
            monkeypatch,
            [
                _started("grep", "2026-12-08T10:00:01Z"),
                _completed("grep", "2026-12-08T10:00:00.800Z", result_preview="ok"),
            ],
        )
        assert [(c.out, c.dur) for c in calls] == [("ok", EMPTY_VALUE)]

    def test_a_started_event_without_a_tool_name_reads_as_unknown(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _tool_calls(
            monkeypatch, [{"name": "tool.call.started", "payload": None, "timestamp": None}]
        )
        assert calls == [
            ToolCallRow(tool="unknown", inp="{}", out=EMPTY_VALUE, dur=EMPTY_VALUE, ts=EMPTY_VALUE)
        ]

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            ("not a time", "2026-12-08T10:15:30Z"),
            ("2026-12-08T10:15:30Z", "not a time"),
            ("2026-12-08T10:15:30Z", None),
            ("2026-12-08T10:15:30", "2026-12-08T10:15:31Z"),
            ("2026-12-08T10:15:30Z", 1765188931),
        ],
    )
    def test_an_unreadable_pair_of_timestamps_leaves_the_duration_empty(
        self, monkeypatch: pytest.MonkeyPatch, start: str, end: object
    ) -> None:
        calls = _tool_calls(
            monkeypatch,
            [
                _started("read_file", start),
                {
                    "name": "tool.call.completed",
                    "payload": {"name": "read_file", "result_preview": "ok"},
                    "timestamp": end,
                },
            ],
        )
        assert [(c.out, c.dur) for c in calls] == [("ok", EMPTY_VALUE)]

    def test_an_unreadable_start_time_is_shown_as_given(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _tool_calls(monkeypatch, [_started("read_file", "yesterday")])
        assert [c.ts for c in calls] == ["yesterday"]

    def test_a_response_that_is_not_a_list_has_no_tool_calls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert _tool_calls(monkeypatch, {"events": [_started("bash", None)]}) == []


class TestMcpInventory:
    def test_each_server_lists_its_tools_under_its_name(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _serve(
            monkeypatch,
            {
                "servers": [
                    {"name": "files", "tools": ["read", "write"]},
                    {"name": None, "tools": [7]},
                    {"name": "empty", "tools": None},
                ]
            },
        )
        servers, tools = GatewayClient("http://gateway.test").mcp_inventory()
        assert [s.name for s in servers] == ["files", "unknown", "empty"]
        assert all(isinstance(s, McpServer) for s in servers)
        assert tools == [
            McpTool.from_api("read", "files"),
            McpTool.from_api("write", "files"),
            McpTool.from_api("7", "unknown"),
        ]


class TestEnabledToggles:
    @pytest.mark.parametrize("enabled", [True, False])
    def test_setting_a_capability_sends_the_flag(
        self, monkeypatch: pytest.MonkeyPatch, enabled: bool
    ) -> None:
        sent = _serve(monkeypatch, {"ok": True})
        result = GatewayClient("http://gateway.test").set_capability_enabled(
            "gmail", enabled=enabled
        )
        assert result == {"ok": True}
        assert [(r.method, r.url.path, json.loads(r.content)) for r in sent] == [
            ("PUT", "/capabilities/gmail/enabled", {"enabled": enabled})
        ]

    @pytest.mark.parametrize("enabled", [True, False])
    def test_setting_a_schedule_sends_the_flag(
        self, monkeypatch: pytest.MonkeyPatch, enabled: bool
    ) -> None:
        sent = _serve(monkeypatch, {"ok": True})
        result = GatewayClient("http://gateway.test").set_schedule_enabled("daily", enabled=enabled)
        assert result == {"ok": True}
        assert [(r.method, r.url.path, json.loads(r.content)) for r in sent] == [
            ("PUT", "/schedules/daily/enabled", {"enabled": enabled})
        ]
