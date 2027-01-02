"""Worker pack manifest v2 directory validation, fixture staging, and offline test runner."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any

from hachi.core.skills._pack_v2 import MANIFEST_VERSION_V2, PackVerification

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from hachi.core.skills._og_pack import OgPackManifest

_IGNORED_PACK_FILES = frozenset({"pack.toml", ".installed.toml"})


@dataclass(frozen=True, slots=True)
class PackValidationReport:
    """Result of validating a pack directory without performing side effects."""

    valid: bool
    manifest_version: int
    pack_id: str
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PackTestResult:
    """Outcome of running one offline fixture test case for a v2 worker pack."""

    test_id: str
    fixture: str
    passed: bool
    check_results: dict[str, str]
    mismatches: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PackTestReport:
    """Aggregated result of running all offline fixture tests in a pack."""

    pack_id: str
    passed: bool
    results: tuple[PackTestResult, ...] = ()


def _safe_rel_path(pack_root: Path, relative: str) -> Path | None:
    if (
        not relative
        or "\x00" in relative
        or Path(relative).is_absolute()
        or PureWindowsPath(relative).is_absolute()
        or ".." in relative.replace("\\", "/").split("/")
    ):
        return None
    resolved = (pack_root / relative).resolve()
    if resolved == pack_root or not resolved.is_relative_to(pack_root):
        return None
    return resolved


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render_v2_consent_lines(manifest: OgPackManifest) -> list[str]:
    """Return consent-sheet summary lines describing v2 verification checks and tests."""
    if manifest.v2 is None:
        return []
    lines = [
        "\n  Manifest version: v2",
        f"  Verification: {len(manifest.v2.verification)} check(s), "
        f"{len(manifest.v2.tests)} offline test(s)",
    ]
    lines.extend(
        f"    ·  [{check.kind}] {check.id}: {check.description}"
        for check in manifest.v2.verification
    )
    return lines


def stage_pack_fixtures(source_root: Path, stage_root: Path, manifest: OgPackManifest) -> None:
    """Copy declared v2 fixture files safely into the staging directory before checksum checks."""
    if manifest.v2 is None:
        return
    for test_case in manifest.v2.tests:
        src = _safe_rel_path(source_root, test_case.fixture)
        if src is None or src.is_symlink() or not src.is_file():
            continue
        dst = _safe_rel_path(stage_root, test_case.fixture)
        if dst is None:
            raise ValueError(
                f"Unsafe fixture destination outside pack directory: {test_case.fixture}"
            )
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def validate_pack_dir(
    pack_dir: Path,
    *,
    signature_verifier: Callable[[Path, OgPackManifest], bool] | None = None,
) -> PackValidationReport:
    """Validate a pack directory's manifest, checksums, fixtures, and optional signature."""
    from hachi.core.skills._og_pack import parse_pack_toml, verify_pack_checksums

    pack_root = pack_dir.resolve()
    toml_path = pack_root / "pack.toml"
    if not toml_path.is_file():
        return PackValidationReport(
            valid=False,
            manifest_version=0,
            pack_id="",
            errors=(f"pack.toml not found in {pack_dir}",),
        )

    try:
        manifest = parse_pack_toml(toml_path.read_bytes())
    except (ValueError, KeyError) as exc:
        return PackValidationReport(valid=False, manifest_version=0, pack_id="", errors=(str(exc),))

    errors: list[str] = list(verify_pack_checksums(pack_root, manifest))
    if manifest.manifest_version == MANIFEST_VERSION_V2 and manifest.v2 is not None:
        distributed = {
            p.relative_to(pack_root).as_posix()
            for p in pack_root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.name not in _IGNORED_PACK_FILES
        }
        errors.extend(
            f"file missing from sha256s: {rel}"
            for rel in sorted(distributed - set(manifest.sha256s.keys()))
        )

        for test_case in manifest.v2.tests:
            fixture_path = _safe_rel_path(pack_root, test_case.fixture)
            if fixture_path is None or not fixture_path.is_file():
                errors.append(f"missing fixture for test '{test_case.id}': {test_case.fixture}")
                continue
            try:
                json.loads(fixture_path.read_text(encoding="utf-8"))
            except ValueError as exc:
                errors.append(f"invalid JSON in fixture '{test_case.fixture}': {exc}")

    if signature_verifier is not None and not signature_verifier(pack_root, manifest):
        errors.append("pack signature verification failed")

    return PackValidationReport(
        valid=not errors,
        manifest_version=manifest.manifest_version,
        pack_id=manifest.id,
        errors=tuple(errors),
    )


def _evaluate_check(check: PackVerification, observation: Mapping[str, Any] | None) -> str:
    """Evaluate one declarative check against an offline fixture observation."""
    if observation is None:
        return "failed"
    exp = check.expectation
    if check.kind == "content_contains":
        text = str(observation.get("text") or observation.get("content") or "")
        needles = exp.get("contains", [])
        if isinstance(needles, str):
            needles = [needles]
        return "passed" if all(str(n) in text for n in needles) else "failed"
    if check.kind == "url_reachable":
        status = observation.get("status_code")
        if isinstance(status, int):
            return "passed" if 200 <= status < 400 else "failed"
        return "passed" if observation.get("reachable") is True else "failed"
    return "passed" if all(observation.get(k) == v for k, v in exp.items()) else "failed"


def run_pack_tests(pack_dir: Path) -> PackTestReport:
    """Execute a v2 pack's declarative offline fixture tests with zero network or live writes."""
    from hachi.core.skills._og_pack import parse_pack_toml

    pack_root = pack_dir.resolve()
    validation = validate_pack_dir(pack_root)
    if not validation.valid:
        raise ValueError(f"Pack validation failed: {'; '.join(validation.errors)}")

    manifest = parse_pack_toml((pack_root / "pack.toml").read_bytes())
    if manifest.v2 is None or not manifest.v2.tests:
        return PackTestReport(pack_id=manifest.id, passed=True, results=())

    checks_by_id = {c.id: c for c in manifest.v2.verification}
    results: list[PackTestResult] = []
    for test_case in manifest.v2.tests:
        fixture_path = _safe_rel_path(pack_root, test_case.fixture)
        if fixture_path is None:
            raise ValueError(f"Unsafe fixture path: {test_case.fixture!r}")
        data = json.loads(fixture_path.read_text(encoding="utf-8"))
        observations = data.get("observations", {}) if isinstance(data, dict) else {}

        actual_outcomes: dict[str, str] = {}
        mismatches: list[str] = []
        for check_id, expected_status in test_case.expect.items():
            obs = observations.get(check_id) if isinstance(observations, dict) else None
            obs_map = obs if isinstance(obs, dict) else None
            actual = _evaluate_check(checks_by_id[check_id], obs_map)
            actual_outcomes[check_id] = actual
            if actual != expected_status:
                mismatches.append(f"{check_id}: expected {expected_status}, got {actual}")

        results.append(
            PackTestResult(
                test_id=test_case.id,
                fixture=test_case.fixture,
                passed=not mismatches,
                check_results=actual_outcomes,
                mismatches=tuple(mismatches),
            )
        )

    return PackTestReport(
        pack_id=manifest.id,
        passed=all(r.passed for r in results),
        results=tuple(results),
    )


def compute_pack_sha256s(pack_dir: Path) -> dict[str, str]:
    """Compute canonical relative-path SHA-256 hashes for all distributed files in *pack_dir*."""
    pack_root = pack_dir.resolve()
    return {
        p.relative_to(pack_root).as_posix(): _file_sha256(p)
        for p in sorted(pack_root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p.name not in _IGNORED_PACK_FILES
    }
