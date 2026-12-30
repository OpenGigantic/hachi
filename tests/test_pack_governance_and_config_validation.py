"""Regression and unit tests for .ogpack atomic install, governance, and config validation."""

from __future__ import annotations

import hashlib
import tomllib
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from hachi.core.config import ResolvedConfig, validate_config
from hachi.core.skills import (
    install_ogpack_from_dir,
    list_ogpacks,
    parse_pack_toml,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_failed_checksum_leaves_no_unverified_pack_files(tmp_path: Path) -> None:
    """A checksum mismatch must not leave tampered .og files in skills_dir/packs/<id>."""
    src = tmp_path / "src_pack"
    src.mkdir()
    (src / "evil.og").write_text("::node[x]\n::dense\nTampered.\n", encoding="utf-8")
    (src / "pack.toml").write_text(
        'id = "bad-pack"\n'
        'semver = "1.0.0"\n'
        "[sha256s]\n"
        '"evil.og" = "0000000000000000000000000000000000000000000000000000000000000000"\n',
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"

    with pytest.raises(ValueError, match="integrity check failed"):
        install_ogpack_from_dir(src, skills_dir, confirm=False)

    assert not (skills_dir / "packs" / "bad-pack").exists()
    assert list_ogpacks(skills_dir) == []


def test_installed_meta_escapes_quotes_backslashes_and_newlines(tmp_path: Path) -> None:
    """Special characters in source/description/author produce valid .installed.toml."""
    src = tmp_path / "src_pack"
    src.mkdir()
    og_bytes = b"::node[hello]\n::dense\nHello.\n"
    (src / "hello.og").write_bytes(og_bytes)
    digest = hashlib.sha256(og_bytes).hexdigest()
    (src / "pack.toml").write_text(
        'id = "quote-pack"\n'
        'semver = "1.2.3"\n'
        'description = "Handles \\"quoted\\" text\\nand newlines"\n'
        'author = "Dev \\\\ Ops"\n'
        'scopes = ["fs.read"]\n'
        'fs_paths = ["docs", "reports/q4"]\n'
        "[sha256s]\n"
        f'"hello.og" = "{digest}"\n',
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"

    manifest, files = install_ogpack_from_dir(
        src,
        skills_dir,
        source=r"C:\Users\alice\packs\quote-pack.ogpack",
        confirm=False,
    )
    assert files == ["hello.og"]
    assert manifest.id == "quote-pack"

    meta_path = skills_dir / "packs" / "quote-pack" / ".installed.toml"
    parsed = tomllib.loads(meta_path.read_text(encoding="utf-8"))
    assert parsed["source"] == r"C:\Users\alice\packs\quote-pack.ogpack"
    assert '"quoted"' in parsed["description"]
    assert parsed["author"] == "Dev \\ Ops"
    assert parsed["fs_paths"] == ["docs", "reports/q4"]


def test_pack_governance_enforces_scopes_fs_paths_and_schedule_budget(tmp_path: Path) -> None:
    """PackGovernancePolicy enforces declared scopes, contained paths, and schedule limits."""
    from hachi.core.skills import PackGovernancePolicy

    manifest = parse_pack_toml(
        'id = "ops-pack"\n'
        'semver = "1.0.0"\n'
        'scopes = ["fs.read", "schedule.add"]\n'
        'fs_paths = ["allowed_dir"]\n'
        "[schedule_budget]\n"
        "max_runs_per_day = 3\n"
        "max_cost_per_run = 0.25\n"
    )
    workspace = tmp_path / "ws"
    (workspace / "allowed_dir").mkdir(parents=True)
    (workspace / "secret_dir").mkdir(parents=True)
    allowed_file = workspace / "allowed_dir" / "notes.txt"
    allowed_file.write_text("ok", encoding="utf-8")
    secret_file = workspace / "secret_dir" / "keys.txt"
    secret_file.write_text("secret", encoding="utf-8")
    escape_link = workspace / "allowed_dir" / "escape.txt"
    escape_link.symlink_to(secret_file)

    policy = PackGovernancePolicy.from_manifest(manifest, workspace_dir=workspace)
    assert policy.check_scope("fs.read").allowed
    assert not policy.check_scope("shell.write").allowed

    assert policy.check_fs_path(allowed_file).allowed
    assert not policy.check_fs_path(secret_file).allowed
    assert not policy.check_fs_path(escape_link).allowed

    assert policy.check_schedule_budget(runs_today=2, estimated_cost_usd=0.20).allowed
    assert not policy.check_schedule_budget(runs_today=3, estimated_cost_usd=0.10).allowed
    assert not policy.check_schedule_budget(runs_today=0, estimated_cost_usd=0.50).allowed


def test_validate_config_checks_files_memory_observability_and_resilience() -> None:
    """validate_config validates extended sections without regressing valid configs."""
    valid = validate_config(ResolvedConfig())
    assert valid["ok"] is True
    names = {c["name"] for c in valid["checks"]}
    assert {
        "files_scan_hook",
        "files_max_size_bytes",
        "memory_backend",
        "observability_exporter",
    } <= names

    bad_cfg = SimpleNamespace(
        provider=SimpleNamespace(kind="anthropic", model="claude-haiku-5-5", allowed_models=[]),
        permissions=SimpleNamespace(tier="guided"),
        agent=SimpleNamespace(max_tokens=4096),
        files=SimpleNamespace(scan_hook="unknown_scanner", max_size_bytes=0),
        memory=SimpleNamespace(backend="chroma_legacy"),
        observability=SimpleNamespace(exporter="datadog_unsupported"),
        routing=SimpleNamespace(
            resilience=SimpleNamespace(max_attempts=0, timeout_s=-5.0),
        ),
    )
    res = validate_config(bad_cfg)
    assert res["ok"] is False
    failed = {c["name"] for c in res["checks"] if not c["ok"]}
    assert failed == {
        "files_scan_hook",
        "files_max_size_bytes",
        "memory_backend",
        "observability_exporter",
        "routing_resilience",
    }
