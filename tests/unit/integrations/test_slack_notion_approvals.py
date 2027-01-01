"""BB-1522: Slack and Notion write tools enforce ActionApprover before mutating external state."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.integrations.registry import NATIVE_INTEGRATIONS

if TYPE_CHECKING:
    from pathlib import Path


class _StubApprover:
    """Deterministic ActionApprover for verifying integration write gates."""

    def __init__(self, *, approved: bool, reason: str = "policy decision") -> None:
        self.approved = approved
        self.reason = reason
        self.calls: list[tuple[str, str, str]] = []

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        self.calls.append((action, summary, detail))
        return (self.approved, self.reason)


class _StubVault:
    """Vault double that supplies test tokens without touching the OS keyring."""

    _TOKENS: dict[str, str] = {
        "slack_bot_token": "stub-slack-bot-credential",
        "slack_user_token": "stub-slack-user-credential",
        "notion_api_key": "stub-notion-credential",
    }

    def get_token(self, key: str, *, prompt_if_missing: bool = True) -> str:
        del prompt_if_missing
        if key not in self._TOKENS:
            raise ValueError(f"missing {key}")
        return self._TOKENS[key]


def _registry_for(
    integration_id: str,
    approver: _StubApprover | None,
    monkeypatch: pytest.MonkeyPatch,
) -> ToolRegistry:
    monkeypatch.setattr("hachi.core.security._credential_vault.CredentialVault", _StubVault)
    entry = next(item for item in NATIVE_INTEGRATIONS if item.id == integration_id)
    registry = ToolRegistry()
    for service in entry.services(approver):
        service.register_tools(registry)
    return registry


def _call(registry: ToolRegistry, name: str, payload: dict[str, Any]) -> str:
    return str(registry.execute(ToolCall(id="tc-1", name=name, input=payload)))


def _block_network(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def _handle(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "slack.com" in str(request.url):
            if request.url.path.endswith("/files.getUploadURLExternal"):
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "upload_url": "https://files.slack.com/upload/v1/abc",
                        "file_id": "F123",
                    },
                    request=request,
                )
            return httpx.Response(200, json={"ok": True, "ts": "1700000000.1"}, request=request)
        return httpx.Response(
            200,
            json={"id": "page-1", "url": "https://notion.example/page-1", "results": []},
            request=request,
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _handle)
    return requests


@pytest.mark.parametrize(
    ("tool_name", "payload"),
    [
        ("slack_send_message", {"channel_id": "C123", "text": "Deploy complete"}),
        (
            "slack_add_reaction",
            {"channel_id": "C123", "timestamp": "1700000.1", "emoji_name": "ok"},
        ),
    ],
)
def test_slack_writes_are_blocked_when_denied_or_unwired(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    payload: dict[str, Any],
) -> None:
    sent = _block_network(monkeypatch)
    denier = _StubApprover(approved=False, reason="denied by user")

    denied_reg = _registry_for("slack", denier, monkeypatch)
    denied_result = _call(denied_reg, tool_name, payload)
    assert "Action not approved" in denied_result
    assert "denied by user" in denied_result
    assert len(denier.calls) == 1
    assert denier.calls[0][0] == tool_name
    assert sent == []

    unwired_reg = _registry_for("slack", None, monkeypatch)
    unwired_result = _call(unwired_reg, tool_name, payload)
    assert "Action not approved" in unwired_result
    assert sent == []


def test_slack_upload_file_checks_approval_before_touching_network_or_disk(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sent = _block_network(monkeypatch)
    denier = _StubApprover(approved=False, reason="no uploads")
    reg = _registry_for("slack", denier, monkeypatch)

    result = _call(
        reg,
        "slack_upload_file",
        {
            "channel_id": "C123",
            "file_path": str(tmp_path / "missing.txt"),
            "initial_comment": "report",
        },
    )
    assert "Action not approved" in result
    assert len(denier.calls) == 1
    assert denier.calls[0][0] == "slack_upload_file"
    assert sent == []

    sample = tmp_path / "report.txt"
    sample.write_text("hello", encoding="utf-8")
    approver = _StubApprover(approved=True)
    approved_reg = _registry_for("slack", approver, monkeypatch)
    ok_result = _call(
        approved_reg,
        "slack_upload_file",
        {"channel_id": "C123", "file_path": str(sample), "initial_comment": "report"},
    )
    assert "Successfully uploaded report.txt" in ok_result
    assert len(approver.calls) == 1
    assert len(sent) == 3


@pytest.mark.parametrize(
    ("tool_name", "payload"),
    [
        (
            "notion_create_page",
            {
                "parent_id": "parent-1",
                "parent_type": "page",
                "title": "Runbook",
                "content": "Step 1",
            },
        ),
        ("notion_append_to_page", {"page_id": "page-1", "content": "More notes"}),
        ("notion_archive_page", {"page_id": "page-1"}),
    ],
)
def test_notion_writes_are_blocked_when_denied_or_unwired(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    payload: dict[str, Any],
) -> None:
    sent = _block_network(monkeypatch)
    denier = _StubApprover(approved=False, reason="denied by policy")

    denied_reg = _registry_for("notion", denier, monkeypatch)
    denied_result = _call(denied_reg, tool_name, payload)
    assert "Action not approved" in denied_result
    assert "denied by policy" in denied_result
    assert len(denier.calls) == 1
    assert denier.calls[0][0] == tool_name
    assert sent == []

    unwired_reg = _registry_for("notion", None, monkeypatch)
    unwired_result = _call(unwired_reg, tool_name, payload)
    assert "Action not approved" in unwired_result
    assert sent == []


def test_notion_writes_succeed_when_approved_and_reads_skip_approver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _block_network(monkeypatch)
    approver = _StubApprover(approved=True)
    reg = _registry_for("notion", approver, monkeypatch)

    read_out = _call(reg, "notion_read_page", {"page_id": "page-1"})
    assert "Page is empty" in read_out
    assert approver.calls == []

    create_out = _call(
        reg,
        "notion_create_page",
        {"parent_id": "p1", "parent_type": "page", "title": "Spec", "content": "Details"},
    )
    assert "Successfully created page 'Spec'" in create_out
    assert [call[0] for call in approver.calls] == ["notion_create_page"]
    assert len(sent) == 2
