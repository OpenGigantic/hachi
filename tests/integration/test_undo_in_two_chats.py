"""BB-1070, BB-1072: a chat takes back only its own changes, and names the file before."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

import pytest

from hachi.core.config import get_hachi_paths
from hachi.gateway.orchestrator import boot_agent
from hachi.gateway.schedule_runs import boot_for_run, send_task
from hachi.jobs.scheduler import Schedule, ScheduleKind
from tests.integration.gateway_restarts import Gateway, World, pending, run_gateway, set_tier

_NOTHING = "Nothing to roll back"


@pytest.fixture
def folder(world: World, tmp_path: Path) -> Path:
    """A folder that every chat may write to, after a question before a file is deleted."""
    set_tier("guided", tmp_path)
    return tmp_path


def _write(gateway: Gateway, chat: str, file: Path, text: str) -> None:
    gateway.call_tool(chat, "write_file", path=str(file), content=text)
    assert file.read_text(encoding="utf-8") == text


def _undo(gateway: Gateway, chat: str, **where: str) -> tuple[list[dict[str, Any]], str]:
    """Let *chat* undo, agree to whatever it asks, and return the questions and its answer."""
    asked = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        undo = pool.submit(gateway.call_tool, chat, "rollback_changes", **where)
        while not wait([undo], timeout=0.02).done:
            for request in pending(gateway):
                asked.append(request)
                answer = {"action": "allow_once", "rationale": ""}
                gateway.http.post(f"/approvals/{request['request_id']}", json=answer)
    return asked, undo.result()


def test_a_chat_does_not_take_back_what_another_chat_wrote(folder: Path) -> None:
    report = folder / "report.txt"
    with run_gateway() as gateway:
        writer, other = gateway.open_session(), gateway.open_session()
        _write(gateway, writer, report, "the numbers")

        assert _NOTHING in _undo(gateway, other)[1]
        asked, answer = _undo(gateway, other, path=str(report))
        assert _NOTHING in answer
        assert "another chat" in answer
        assert asked == []
        assert report.read_text(encoding="utf-8") == "the numbers"

        _undo(gateway, writer)
        assert not report.exists()


def test_the_question_names_the_file_and_what_happens_to_it(folder: Path) -> None:
    old, new = folder / "app.ini", folder / "report.txt"
    old.write_text("port = 8080\n", encoding="utf-8")
    with run_gateway() as gateway:
        chat = gateway.open_session()
        _write(gateway, chat, old, "port = 9090\n")
        _write(gateway, chat, new, "the numbers")

        [removal], removed = _undo(gateway, chat)
        [restore], restored = _undo(gateway, chat)

    assert removal["target"].startswith(f"Remove {str(new.resolve())!r}")
    assert "It deletes files" in removal["reason"]
    assert "Removed" in removed
    assert not new.exists()
    assert restore["target"].startswith(f"Restore {str(old.resolve())!r}")
    assert "It replaces the file" in restore["reason"]
    assert "Restored" in restored
    assert old.read_text(encoding="utf-8") == "port = 8080\n"


def test_a_chat_can_undo_after_a_restart(folder: Path) -> None:
    mine, theirs = folder / "mine.txt", folder / "theirs.txt"
    with run_gateway() as gateway:
        chat, other = gateway.open_session(), gateway.open_session()
        _write(gateway, chat, mine, "mine")
        _write(gateway, other, theirs, "theirs")

    with run_gateway() as gateway:
        _undo(gateway, chat)
        assert (mine.exists(), theirs.exists()) == (False, True)
        assert _NOTHING in _undo(gateway, chat)[1]
        _undo(gateway, other)
        assert not theirs.exists()


def test_a_chat_can_undo_after_a_rest(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    mine, theirs = folder / "mine.txt", folder / "theirs.txt"
    with run_gateway() as gateway:
        chat = gateway.open_session()
        _write(gateway, chat, mine, "mine")
        other = gateway.open_session()
        _write(gateway, other, theirs, "theirs")
        assert chat not in gateway.runtime._agents

        _undo(gateway, chat)

    assert (mine.exists(), theirs.exists()) == (False, True)


def test_a_change_from_an_older_version_is_undone_only_by_its_name(folder: Path) -> None:
    """Version 0.4.1 and before didn't save which chat made a change."""
    old = folder / "old.txt"
    old.write_text("new text", encoding="utf-8")
    record = {"id": "0f", "path": str(old.resolve()), "existed": True, "content_ref": "0f.bin"}
    record |= {"label": "write_file", "ts": "2026-12-01T09:30:00+00:00"}
    checkpoints = get_hachi_paths().checkpoints_dir
    (checkpoints / "snapshots").mkdir(parents=True)
    (checkpoints / "snapshots" / "0f.bin").write_text("old text", encoding="utf-8")
    (checkpoints / "index.json").write_text(json.dumps([record]), encoding="utf-8")
    with run_gateway() as gateway:
        chat = gateway.open_session()
        assert "name its file" in _undo(gateway, chat)[1]
        assert old.read_text(encoding="utf-8") == "new text"

        [question], _answer = _undo(gateway, chat, path=str(old))

    assert "It isn't known which chat made that change." in question["target"]
    assert old.read_text(encoding="utf-8") == "old text"


def test_what_a_sub_agent_wrote_belongs_to_the_chat_that_asked_it(folder: Path) -> None:
    report = folder / "report.txt"
    call = {"name": "write_file", "input": {"path": str(report), "content": "by a sub-agent"}}
    task = {"role": "coder", "task": f"CALL {json.dumps(call)}"}
    with run_gateway() as gateway:
        chat, other = gateway.open_session(), gateway.open_session()
        gateway.call_tool(chat, "delegate_task", **task)
        assert report.read_text(encoding="utf-8") == "by a sub-agent"

        assert _NOTHING in _undo(gateway, other)[1]
        assert report.exists()
        _undo(gateway, chat)
        assert not report.exists()


def _run_schedule(name: str, **tool_input: str) -> None:
    call = json.dumps({"name": name, "input": tool_input})
    schedule = Schedule("s1", "report", f"CALL {call}", ScheduleKind.CRON, cron="0 9 * * *")
    agent = boot_for_run(schedule, boot_agent)
    try:
        send_task(agent, schedule)
    finally:
        agent.shutdown()


def test_the_runs_of_a_schedule_undo_only_their_own_changes(folder: Path) -> None:
    settings = get_hachi_paths().global_config_toml
    with settings.open("a", encoding="utf-8") as file:  # Nobody can be asked in a schedule.
        file.write("\n[permissions.ask_before]\ndelete_files = false\n")
    scheduled, written = folder / "scheduled.txt", folder / "written.txt"

    _run_schedule("write_file", path=str(scheduled), content="by a schedule")
    with run_gateway() as gateway:
        chat = gateway.open_session()
        assert _NOTHING in _undo(gateway, chat)[1]
        _write(gateway, chat, written, "by a chat")
    _run_schedule("rollback_changes")

    assert (scheduled.exists(), written.exists()) == (False, True)
