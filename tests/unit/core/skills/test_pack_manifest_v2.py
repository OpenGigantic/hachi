"""ADR-0011 Step 4 (WP-21) tests for worker pack manifest v2, validation, and offline pack tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.skills import (
    MANIFEST_VERSION_V1,
    MANIFEST_VERSION_V2,
    compute_pack_sha256s,
    install_ogpack_from_dir,
    parse_pack_toml,
    render_consent_sheet,
    render_scope_diff,
    run_pack_tests,
    validate_pack_dir,
)

PACKS_ROOT = Path(__file__).resolve().parents[4] / "src" / "hachi" / "packs"
SHIPPED_PACKS = (
    "crm-agent",
    "finance-agent",
    "inbox-sentinel",
    "meeting-copilot",
    "research-agent",
)


@pytest.mark.parametrize("pack_name", SHIPPED_PACKS)
def test_shipped_pack_validates_and_passes_offline_tests(pack_name: str) -> None:
    pack_dir = PACKS_ROOT / pack_name
    manifest = parse_pack_toml((pack_dir / "pack.toml").read_bytes())
    assert manifest.manifest_version == MANIFEST_VERSION_V2
    assert manifest.v2 is not None
    assert manifest.v2.provenance is not None
    assert len(manifest.v2.tests) >= 2

    validation = validate_pack_dir(pack_dir)
    assert validation.valid, validation.errors
    assert validation.manifest_version == MANIFEST_VERSION_V2

    test_report = run_pack_tests(pack_dir)
    assert test_report.passed, test_report.results
    assert any("negative" in res.fixture for res in test_report.results)

    sheet = render_consent_sheet(manifest)
    assert "Manifest version: v2" in sheet
    assert "Verification:" in sheet


def test_v1_manifest_still_parses_and_installs_with_schedule_budget(tmp_path: Path) -> None:
    pack_dir = tmp_path / "legacy-pack"
    pack_dir.mkdir()
    (pack_dir / "legacy.og").write_text("# legacy skill\n", encoding="utf-8")
    (pack_dir / "pack.toml").write_text(
        'id = "legacy-pack"\n'
        'semver = "1.0.0"\n'
        'description = "Legacy v1 pack"\n'
        'scopes = ["gmail.read"]\n'
        "unknown_future_key = 42\n\n"
        "[schedule_budget]\n"
        "max_runs_per_day = 5\n"
        "max_cost_per_run = 0.02\n",
        encoding="utf-8",
    )

    manifest = parse_pack_toml((pack_dir / "pack.toml").read_bytes())
    assert manifest.manifest_version == MANIFEST_VERSION_V1
    assert manifest.v2 is None
    assert manifest.schedule_budget.max_runs_per_day == 5

    skills_dir = tmp_path / "skills"
    installed, files = install_ogpack_from_dir(pack_dir, skills_dir, confirm=False)
    assert installed.id == "legacy-pack"
    assert files == ["legacy.og"]


def test_v2_parser_rejects_unknown_keys_scopes_duplicates_and_bad_kinds() -> None:
    base = (PACKS_ROOT / "inbox-sentinel" / "pack.toml").read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="Unknown key"):
        parse_pack_toml('extra_unknown_field = "nope"\n' + base)

    with pytest.raises(ValueError, match="Unknown scope token"):
        parse_pack_toml(base.replace('"slack.send"', '"bogus.scope"'))

    with pytest.raises(ValueError, match="Unknown verification check kind"):
        parse_pack_toml(base.replace('kind = "remote_readback"', 'kind = "arbitrary_python"'))

    with pytest.raises(ValueError, match="Invalid sha256 digest syntax"):
        parse_pack_toml(
            base.replace(
                "9e0f59768f606fe97d65e221742266561328de8ba1d61bb8a948842c2a5c02b9",
                "not-a-hex-digest",
            )
        )

    with pytest.raises(ValueError, match="Duplicate or empty input id"):
        parse_pack_toml(
            base
            + '\n[[inputs]]\nid = "mailbox_query"\ntype = "string"\n'
            + 'required = false\ndescription = "dup"\n'
        )

    with pytest.raises(ValueError, match="Malformed pack signature"):
        parse_pack_toml('signature = "invalid signature with spaces!"\n' + base)


def test_validate_pack_dir_catches_missing_checksum_mismatch_missing_fixture_and_bad_sig(
    tmp_path: Path,
) -> None:
    # Checksum mismatch
    tampered = tmp_path / "tampered"
    shutil.copytree(PACKS_ROOT / "inbox-sentinel", tampered)
    (tampered / "inbox_sentinel.og").write_text("# modified\n", encoding="utf-8")
    report = validate_pack_dir(tampered)
    assert not report.valid
    assert any("hash mismatch" in err for err in report.errors)

    # Extra unhashed file in pack directory
    extra = tmp_path / "extra"
    shutil.copytree(PACKS_ROOT / "crm-agent", extra)
    (extra / "unlisted.txt").write_text("surprise", encoding="utf-8")
    extra_report = validate_pack_dir(extra)
    assert not extra_report.valid
    assert any("file missing from sha256s: unlisted.txt" in err for err in extra_report.errors)

    # Missing fixture file
    missing_fix = tmp_path / "missing-fix"
    shutil.copytree(PACKS_ROOT / "research-agent", missing_fix)
    (missing_fix / "fixtures" / "negative_unresolved_citation.json").unlink()
    missing_report = validate_pack_dir(missing_fix)
    assert not missing_report.valid
    assert any("missing" in err for err in missing_report.errors)

    # Configured signature verifier rejects bad signature
    clean = tmp_path / "sig-check"
    shutil.copytree(PACKS_ROOT / "finance-agent", clean)
    sig_report = validate_pack_dir(clean, signature_verifier=lambda _d, _m: False)
    assert not sig_report.valid
    assert any("signature verification failed" in err for err in sig_report.errors)
    assert compute_pack_sha256s(clean)


def test_scope_widening_diff_still_renders_for_v2_updates() -> None:
    old = parse_pack_toml((PACKS_ROOT / "finance-agent" / "pack.toml").read_bytes())
    widened_toml = (
        (PACKS_ROOT / "finance-agent" / "pack.toml")
        .read_text(encoding="utf-8")
        .replace('"drive.read",', '"drive.read",\n    "gmail.send",')
    )
    new = parse_pack_toml(widened_toml)
    diff = render_scope_diff(old, new)
    assert "gmail.send" in diff
    assert "widens permissions" in diff


def test_cli_pack_validate_and_pack_test_commands(tmp_path: Path) -> None:
    runner = CliRunner()
    pack_dir = PACKS_ROOT / "meeting-copilot"

    val_res = runner.invoke(app, ["pack", "validate", str(pack_dir)])
    assert val_res.exit_code == 0, val_res.output
    assert "Valid pack" in val_res.output

    test_res = runner.invoke(app, ["pack", "test", str(pack_dir)])
    assert test_res.exit_code == 0, test_res.output
    assert "All 2 pack test(s) passed" in test_res.output

    # Tampered pack fails both commands with non-zero exit code.
    bad = tmp_path / "bad-pack"
    shutil.copytree(pack_dir, bad)
    (bad / "meeting_copilot.og").write_text("# tampered\n", encoding="utf-8")
    bad_val = runner.invoke(app, ["pack", "validate", str(bad)])
    assert bad_val.exit_code == 1
    bad_test = runner.invoke(app, ["pack", "test", str(bad)])
    assert bad_test.exit_code == 1
