"""Tests for file checkpoints / rollback (agent edit undo)."""

from __future__ import annotations

from pathlib import Path

from hachi.core.agent import ToolRegistry
from hachi.core.security import PermissionGate
from hachi.core.storage import CheckpointManager
from hachi.tools.os_tools import register_os_tools


def _write_gate(
    tmp_path: Path, name: str, *, allowed: list[Path], blocked: list[Path]
) -> PermissionGate:
    cfg = tmp_path / name
    allowed_str = ",".join(str(p) for p in allowed)
    blocked_str = ",".join(str(p) for p in blocked)
    cfg.write_text(
        "::meta\n"
        "  title: Test Permissions\n"
        "  version: 1.0.0\n"
        "::node[device_access]\n"
        "::config\n"
        "tier=guided\n"
        "::node[filesystem]\n"
        "::config\n"
        f"allowed_paths={allowed_str}\n"
        f"blocked_paths={blocked_str}\n"
        "allow_write=true\n"
        "allow_delete=false\n"
        "max_file_size_mb=50\n",
        encoding="utf-8",
    )
    return PermissionGate(cfg)


def _mgr(tmp_path: Path) -> CheckpointManager:
    return CheckpointManager(tmp_path / "_ckpt")


def test_rollback_restores_overwritten_file(tmp_path: Path) -> None:
    target = tmp_path / "doc.txt"
    target.write_text("original", encoding="utf-8")

    mgr = _mgr(tmp_path)
    mgr.snapshot(target, label="edit")
    target.write_text("modified by agent", encoding="utf-8")

    result = mgr.rollback()
    assert result["status"] == "restored"
    assert target.read_text(encoding="utf-8") == "original"


def test_rollback_removes_newly_created_file(tmp_path: Path) -> None:
    target = tmp_path / "new.txt"
    mgr = _mgr(tmp_path)
    mgr.snapshot(target)  # file does not exist yet
    target.write_text("agent created this", encoding="utf-8")

    result = mgr.rollback()
    assert result["status"] == "removed"
    assert not target.exists()


def test_rollback_is_lifo_and_consumes(tmp_path: Path) -> None:
    a = tmp_path / "a.txt"
    a.write_text("v1", encoding="utf-8")
    mgr = _mgr(tmp_path)

    mgr.snapshot(a)
    a.write_text("v2", encoding="utf-8")
    mgr.snapshot(a)
    a.write_text("v3", encoding="utf-8")

    assert mgr.count() == 2
    mgr.rollback()  # undo v3 -> v2
    assert a.read_text(encoding="utf-8") == "v2"
    mgr.rollback()  # undo v2 -> v1
    assert a.read_text(encoding="utf-8") == "v1"
    assert mgr.count() == 0
    assert mgr.rollback()["status"] == "no_checkpoint"


class _AllowGate:
    max_file_size_bytes = 10_000_000

    def check_path(self, _path: str, _mode: str):
        return type("R", (), {"allowed": True, "reason": ""})()


def test_write_file_tool_snapshots_and_rollback_tool_restores(tmp_path: Path) -> None:
    target = tmp_path / "managed.txt"
    target.write_text("before", encoding="utf-8")

    registry = ToolRegistry()
    mgr = _mgr(tmp_path)
    register_os_tools(registry, gate=_AllowGate(), checkpoints=mgr)

    registry._tools["write_file"](path=str(target), content="after (agent)")
    assert target.read_text(encoding="utf-8") == "after (agent)"

    out = registry._tools["rollback_changes"]()
    assert "Restored" in out
    assert target.read_text(encoding="utf-8") == "before"


def test_rollback_changes_refuses_when_folder_was_closed(tmp_path: Path) -> None:
    folder = tmp_path / "work"
    other = tmp_path / "other"
    folder.mkdir()
    other.mkdir()
    target = folder / "note.txt"
    target.write_text("original", encoding="utf-8")

    mgr = _mgr(tmp_path)
    open_reg = ToolRegistry()
    open_gate = _write_gate(tmp_path, "open.og", allowed=[folder], blocked=[])
    register_os_tools(open_reg, gate=open_gate, checkpoints=mgr)
    open_reg._tools["write_file"](path=str(target), content="edited")
    assert target.read_text(encoding="utf-8") == "edited"
    assert mgr.count() == 1

    closed_reg = ToolRegistry()
    closed_gate = _write_gate(tmp_path, "closed.og", allowed=[other], blocked=[])
    register_os_tools(closed_reg, gate=closed_gate, checkpoints=mgr)
    out_implicit = closed_reg._tools["rollback_changes"]()
    out_explicit = closed_reg._tools["rollback_changes"](path=str(target))
    assert out_implicit.startswith("Permission Denied:")
    assert out_explicit.startswith("Permission Denied:")
    assert target.read_text(encoding="utf-8") == "edited"
    assert mgr.count() == 1

    reopened_reg = ToolRegistry()
    reopen_gate = _write_gate(tmp_path, "reopen.og", allowed=[folder], blocked=[])
    register_os_tools(reopened_reg, gate=reopen_gate, checkpoints=mgr)
    assert "Restored" in reopened_reg._tools["rollback_changes"]()
    assert target.read_text(encoding="utf-8") == "original"
    assert mgr.count() == 0


def test_rollback_changes_refuses_blocked_folder_for_created_file(tmp_path: Path) -> None:
    folder = tmp_path / "secret"
    folder.mkdir()
    target = folder / "created.txt"

    mgr = _mgr(tmp_path)
    open_reg = ToolRegistry()
    open_gate = _write_gate(tmp_path, "open.og", allowed=[folder], blocked=[])
    register_os_tools(open_reg, gate=open_gate, checkpoints=mgr)
    open_reg._tools["write_file"](path=str(target), content="new file")
    assert target.exists()
    assert mgr.count() == 1

    blocked_reg = ToolRegistry()
    blocked_gate = _write_gate(tmp_path, "blocked.og", allowed=[folder], blocked=[folder])
    register_os_tools(blocked_reg, gate=blocked_gate, checkpoints=mgr)
    out = blocked_reg._tools["rollback_changes"]()
    assert out.startswith("Permission Denied:")
    assert target.exists()
    assert mgr.count() == 1
