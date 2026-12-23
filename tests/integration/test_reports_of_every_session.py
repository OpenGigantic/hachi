"""BB-450: the reports about open sessions cover all of them, not only the oldest one."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests.integration.gateway_restarts import (
    Gateway,
    World,
    run_gateway,
    set_tier,
    wait_for_request,
)


@pytest.fixture
def gateway(world: World, tmp_path: Path) -> Iterator[Gateway]:
    set_tier("guided", tmp_path / "allowed")
    with run_gateway() as running:
        yield running


def _decide(gateway: Gateway, session_id: str, path: Path, action: str) -> None:
    """Let the session ask to read *path*, and answer the request."""
    with ThreadPoolExecutor(1) as turns:
        turn = turns.submit(gateway.call_tool, session_id, "read_file", path=str(path))
        request_id = wait_for_request(gateway)
        gateway.http.post(f"/approvals/{request_id}", json={"action": action}).raise_for_status()
        turn.result(timeout=20)


def _emit(gateway: Gateway, session_id: str, name: str, **payload: object) -> None:
    gateway.runtime._agents[session_id]._emit_event(name, payload)


def _names(gateway: Gateway, path: str, field: str, **params: object) -> list[str]:
    response = gateway.http.get(path, params=params)
    response.raise_for_status()
    return [str(entry[field]) for entry in response.json()]


def test_the_audit_has_the_decisions_of_every_session_in_the_order_they_were_made(
    gateway: Gateway, tmp_path: Path
) -> None:
    first, second = gateway.open_session(), gateway.open_session()
    files = [tmp_path / name for name in ("one.txt", "two.txt", "three.txt")]
    for session_id, file, action in zip(
        (first, second, first), files, ("deny", "allow_once", "deny"), strict=True
    ):
        file.write_text("text", encoding="utf-8")
        _decide(gateway, session_id, file, action)

    audit = gateway.http.get("/permissions/audit").json()

    decided = [entry for entry in audit if entry["decision"] != "requested"]
    assert [Path(entry["target"]).name for entry in decided] == [file.name for file in files]
    times = [datetime.fromisoformat(entry["timestamp"]) for entry in audit]
    assert times == sorted(times)
    newest = gateway.http.get("/permissions/audit", params={"limit": 1}).json()
    assert newest == audit[-1:]


def test_jobs_and_sub_agents_of_every_session_are_listed_once(gateway: Gateway) -> None:
    for number, session_id in enumerate((gateway.open_session(), gateway.open_session())):
        _emit(gateway, session_id, "job.started", job_id=f"run-{number}", label=f"Run {number}")
        _emit(gateway, session_id, "job.failed", job_id=f"bad-{number}", error="broken")
        _emit(gateway, session_id, "subagent.completed", role=f"coder-{number}", status="success")
        # Two workers can both report a job that the sessions share.
        _emit(gateway, session_id, "job.started", job_id="shared", label="Shared")

    assert _names(gateway, "/jobs/active", "job_id") == ["run-0", "shared", "run-1"]
    assert _names(gateway, "/jobs/failed", "job_id") == ["bad-0", "bad-1"]
    assert _names(gateway, "/jobs/failed", "job_id", limit=1) == ["bad-1"]
    assert _names(gateway, "/subagents/reports", "role") == ["coder-0", "coder-1"]


def test_a_caller_sees_nothing_of_a_session_that_belongs_to_another(gateway: Gateway) -> None:
    theirs, mine = gateway.open_session(), gateway.open_session()
    gateway.plane.set_session_owner(theirs, "digest-of-another-token")
    for owner, session_id in (("mine", mine), ("theirs", theirs)):
        _emit(gateway, session_id, "permission.decided", tool=owner, decision="approve")
        _emit(gateway, session_id, "job.started", job_id=owner)
        _emit(gateway, session_id, "job.failed", job_id=f"{owner}-failed", error="broken")
        _emit(gateway, session_id, "subagent.completed", role=owner, status="success")

    assert _names(gateway, "/permissions/audit", "tool") == ["mine"]
    assert _names(gateway, "/jobs/active", "job_id") == ["mine"]
    assert _names(gateway, "/jobs/failed", "job_id") == ["mine-failed"]
    assert _names(gateway, "/subagents/reports", "role") == ["mine"]


def test_the_mcp_servers_of_every_session_are_listed_once(gateway: Gateway) -> None:
    for number, session_id in enumerate((gateway.open_session(), gateway.open_session())):
        manager = gateway.runtime._agents[session_id].mcp_manager
        manager.register_boot_failure("shared", "command not found")
        manager.register_boot_failure(f"only-{number}", "command not found")

    # In the newer session the shared server runs, although it failed in the older one.
    manager._servers["shared"] = MagicMock(
        is_alive=True,
        _loading=False,
        _last_error=None,
        transport_kind="stdio",
        tools=[{"name": "f"}],
    )

    inventory = gateway.http.get("/runtime/mcp/inventory").json()

    status = {server["name"]: server["status"] for server in inventory["servers"]}
    assert status == {"only-0": "failed", "only-1": "failed", "shared": "ready"}
    assert (inventory["server_count"], inventory["total_tool_count"]) == (3, 1)
