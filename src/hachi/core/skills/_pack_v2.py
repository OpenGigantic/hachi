"""Worker pack manifest v2 models and strict TOML validation (ADR-0011)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Mapping

MANIFEST_VERSION_V1 = 1
MANIFEST_VERSION_V2 = 2

_INPUT_TYPES = frozenset({"string", "integer", "boolean", "url", "file", "choice"})
_OUTPUT_TYPES = frozenset({"report", "file", "message", "record", "boolean"})
_CHECK_KINDS = frozenset(
    {
        "file_state",
        "remote_readback",
        "schedule_state",
        "url_reachable",
        "content_contains",
        "fixture_assert",
    }
)
_EXPECT_VALUES = frozenset({"passed", "failed"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE_RE = re.compile(r"^[A-Za-z0-9_+/:=.-]{16,4096}$")

_V2_TOP_KEYS = frozenset(
    {
        "manifest_version",
        "id",
        "semver",
        "min_agent_version",
        "description",
        "author",
        "scopes",
        "fs_paths",
        "sha256s",
        "signature",
        "inputs",
        "outputs",
        "verification",
        "tests",
        "budgets",
        "provenance",
    }
)
_INPUT_KEYS = frozenset({"id", "type", "required", "description", "default", "choices"})
_OUTPUT_KEYS = frozenset({"id", "type", "required", "description"})
_VERIFICATION_KEYS = frozenset(
    {"id", "description", "kind", "required", "expectation", "max_attempts", "timeout_seconds"}
)
_TEST_KEYS = frozenset({"id", "description", "fixture", "expect"})
_BUDGET_KEYS = frozenset(
    {"max_runs_per_day", "max_cost_per_run", "max_tool_calls_per_run", "max_side_effects_per_run"}
)
_PROVENANCE_KEYS = frozenset({"publisher", "license", "source_url", "created_at"})


@dataclass(frozen=True, slots=True)
class PackInput:
    """Declarative input parameter in a v2 worker pack manifest."""

    id: str
    type: str
    required: bool
    description: str
    default: object = None
    choices: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PackOutput:
    """Declarative output artifact in a v2 worker pack manifest."""

    id: str
    type: str
    required: bool
    description: str


@dataclass(frozen=True, slots=True)
class PackVerification:
    """Declarative post-action verification check in a v2 worker pack manifest."""

    id: str
    description: str
    kind: str
    required: bool = True
    expectation: dict[str, Any] = field(default_factory=dict)
    max_attempts: int = 1
    timeout_seconds: int = 30


@dataclass(frozen=True, slots=True)
class PackTestCase:
    """Declarative offline fixture test case in a v2 worker pack manifest."""

    id: str
    description: str
    fixture: str
    expect: dict[str, Literal["passed", "failed"]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PackBudgets:
    """Per-pack execution and spend budgets declared under ``[budgets]`` in v2."""

    max_runs_per_day: int = 0
    max_cost_per_run: float = 0.0
    max_tool_calls_per_run: int = 0
    max_side_effects_per_run: int = 0


@dataclass(frozen=True, slots=True)
class PackProvenance:
    """Publisher, license, and source metadata declared under ``[provenance]`` in v2."""

    publisher: str
    license: str
    source_url: str = ""
    created_at: str = ""


@dataclass(frozen=True, slots=True)
class PackManifestV2Extras:
    """All ADR-0011 version-2 declarations attached to an :class:`OgPackManifest`."""

    inputs: tuple[PackInput, ...] = ()
    outputs: tuple[PackOutput, ...] = ()
    verification: tuple[PackVerification, ...] = ()
    tests: tuple[PackTestCase, ...] = ()
    budgets: PackBudgets = field(default_factory=PackBudgets)
    provenance: PackProvenance | None = None


def _check_unknown_keys(raw: Mapping[str, Any], allowed: frozenset[str], context: str) -> None:
    unknown = sorted(set(raw.keys()) - allowed)
    if unknown:
        raise ValueError(f"Unknown key(s) in {context}: {', '.join(unknown)}")


def _validate_url(url: str, label: str) -> str:
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid {label}: {url!r} (expected http:// or https:// URL)")
    return url.strip()


def validate_signature_format(signature: str) -> str:
    """Reject a present but syntactically malformed signature string."""
    if not signature:
        return ""
    stripped = signature.strip()
    if stripped != signature or not _SIGNATURE_RE.match(stripped):
        raise ValueError("Malformed pack signature format.")
    return stripped


def _parse_inputs(raw_items: object) -> tuple[PackInput, ...]:
    if not isinstance(raw_items, list):
        raise ValueError("manifest v2 'inputs' must be a list of tables.")
    seen: set[str] = set()
    parsed: list[PackInput] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"inputs[{idx}] must be a table.")
        _check_unknown_keys(item, _INPUT_KEYS, f"inputs[{idx}]")
        item_id = str(item.get("id", "")).strip()
        if not item_id or item_id in seen:
            raise ValueError(f"Duplicate or empty input id: {item_id!r}")
        seen.add(item_id)
        item_type = str(item.get("type", ""))
        if item_type not in _INPUT_TYPES:
            raise ValueError(f"Unknown input type {item_type!r} for input {item_id!r}.")
        choices_raw = item.get("choices", [])
        choices = tuple(str(c) for c in choices_raw) if isinstance(choices_raw, list) else ()
        if item_type == "choice" and not choices:
            raise ValueError(f"Choice input {item_id!r} must declare non-empty 'choices'.")
        parsed.append(
            PackInput(
                id=item_id,
                type=item_type,
                required=bool(item.get("required", True)),
                description=str(item.get("description", "")).strip(),
                default=item.get("default"),
                choices=choices,
            )
        )
    return tuple(parsed)


def _parse_outputs(raw_items: object) -> tuple[PackOutput, ...]:
    if not isinstance(raw_items, list):
        raise ValueError("manifest v2 'outputs' must be a list of tables.")
    seen: set[str] = set()
    parsed: list[PackOutput] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"outputs[{idx}] must be a table.")
        _check_unknown_keys(item, _OUTPUT_KEYS, f"outputs[{idx}]")
        item_id = str(item.get("id", "")).strip()
        if not item_id or item_id in seen:
            raise ValueError(f"Duplicate or empty output id: {item_id!r}")
        seen.add(item_id)
        item_type = str(item.get("type", ""))
        if item_type not in _OUTPUT_TYPES:
            raise ValueError(f"Unknown output type {item_type!r} for output {item_id!r}.")
        parsed.append(
            PackOutput(
                id=item_id,
                type=item_type,
                required=bool(item.get("required", True)),
                description=str(item.get("description", "")).strip(),
            )
        )
    return tuple(parsed)


def _parse_verification(raw_items: object) -> tuple[PackVerification, ...]:
    if not isinstance(raw_items, list):
        raise ValueError("manifest v2 'verification' must be a list of tables.")
    seen: set[str] = set()
    parsed: list[PackVerification] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"verification[{idx}] must be a table.")
        _check_unknown_keys(item, _VERIFICATION_KEYS, f"verification[{idx}]")
        check_id = str(item.get("id", "")).strip()
        if not check_id or check_id in seen:
            raise ValueError(f"Duplicate or empty verification id: {check_id!r}")
        seen.add(check_id)
        kind = str(item.get("kind", ""))
        if kind not in _CHECK_KINDS:
            raise ValueError(f"Unknown verification check kind {kind!r} for {check_id!r}.")
        max_attempts = int(item.get("max_attempts", 1))
        if not 1 <= max_attempts <= 3:
            raise ValueError(f"verification {check_id!r} max_attempts must be between 1 and 3.")
        timeout_seconds = int(item.get("timeout_seconds", 30))
        if timeout_seconds < 1:
            raise ValueError(f"verification {check_id!r} timeout_seconds must be positive.")
        exp_raw = item.get("expectation", {})
        if not isinstance(exp_raw, dict):
            raise ValueError(f"verification {check_id!r} expectation must be a table.")
        parsed.append(
            PackVerification(
                id=check_id,
                description=str(item.get("description", "")).strip(),
                kind=kind,
                required=bool(item.get("required", True)),
                expectation=dict(exp_raw),
                max_attempts=max_attempts,
                timeout_seconds=timeout_seconds,
            )
        )
    return tuple(parsed)


def _parse_tests(raw_items: object, check_ids: frozenset[str]) -> tuple[PackTestCase, ...]:
    if not isinstance(raw_items, list):
        raise ValueError("manifest v2 'tests' must be a list of tables.")
    seen: set[str] = set()
    parsed: list[PackTestCase] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"tests[{idx}] must be a table.")
        _check_unknown_keys(item, _TEST_KEYS, f"tests[{idx}]")
        test_id = str(item.get("id", "")).strip()
        if not test_id or test_id in seen:
            raise ValueError(f"Duplicate or empty test id: {test_id!r}")
        seen.add(test_id)
        fixture = str(item.get("fixture", "")).strip()
        if not fixture:
            raise ValueError(f"Test {test_id!r} must declare a fixture path.")
        expect_raw = item.get("expect", {})
        if not isinstance(expect_raw, dict) or not expect_raw:
            raise ValueError(f"Test {test_id!r} must declare non-empty 'expect' outcomes.")
        expect: dict[str, Literal["passed", "failed"]] = {}
        for cid, outcome in expect_raw.items():
            cid_str = str(cid)
            if cid_str not in check_ids:
                raise ValueError(f"Test {test_id!r} references unknown check id {cid_str!r}.")
            if outcome not in _EXPECT_VALUES:
                raise ValueError(
                    f"Test {test_id!r} check {cid_str!r} must expect 'passed' or 'failed'."
                )
            expect[cid_str] = "passed" if outcome == "passed" else "failed"
        parsed.append(
            PackTestCase(
                id=test_id,
                description=str(item.get("description", "")).strip(),
                fixture=fixture,
                expect=expect,
            )
        )
    return tuple(parsed)


def _parse_budgets(raw: object) -> PackBudgets:
    if raw is None:
        return PackBudgets()
    if not isinstance(raw, dict):
        raise ValueError("manifest v2 'budgets' must be a table.")
    _check_unknown_keys(raw, _BUDGET_KEYS, "budgets")
    budgets = PackBudgets(
        max_runs_per_day=int(raw.get("max_runs_per_day", 0)),
        max_cost_per_run=float(raw.get("max_cost_per_run", 0.0)),
        max_tool_calls_per_run=int(raw.get("max_tool_calls_per_run", 0)),
        max_side_effects_per_run=int(raw.get("max_side_effects_per_run", 0)),
    )
    if (
        budgets.max_runs_per_day < 0
        or budgets.max_cost_per_run < 0
        or budgets.max_tool_calls_per_run < 0
        or budgets.max_side_effects_per_run < 0
    ):
        raise ValueError("Budget limits must be non-negative.")
    return budgets


def _parse_provenance(raw: object) -> PackProvenance:
    if not isinstance(raw, dict):
        raise ValueError("manifest v2 requires a '[provenance]' table.")
    _check_unknown_keys(raw, _PROVENANCE_KEYS, "provenance")
    publisher = str(raw.get("publisher", "")).strip()
    spdx_license = str(raw.get("license", "")).strip()
    if not publisher:
        raise ValueError("provenance.publisher is required in manifest v2.")
    if not spdx_license:
        raise ValueError("provenance.license is required in manifest v2.")
    raw_url = str(raw.get("source_url", "")).strip()
    source_url = _validate_url(raw_url, "provenance.source_url") if raw_url else ""
    return PackProvenance(
        publisher=publisher,
        license=spdx_license,
        source_url=source_url,
        created_at=str(raw.get("created_at", "")).strip(),
    )


def parse_v2_manifest_extras(
    raw: Mapping[str, Any], known_scopes: Mapping[str, str]
) -> PackManifestV2Extras:
    """Strictly parse and validate ADR-0011 manifest v2 fields."""
    _check_unknown_keys(raw, _V2_TOP_KEYS, "pack.toml")

    scopes = raw.get("scopes", [])
    if not isinstance(scopes, list):
        raise ValueError("scopes must be a list of strings.")
    for scope in scopes:
        if not isinstance(scope, str) or scope not in known_scopes:
            raise ValueError(f"Unknown scope token in manifest v2: {scope!r}")

    sha256s = raw.get("sha256s", {})
    if not isinstance(sha256s, dict) or not sha256s:
        raise ValueError("manifest v2 requires non-empty '[sha256s]' checksums.")
    for filename, digest in sha256s.items():
        if not isinstance(digest, str) or not _SHA256_RE.match(digest):
            raise ValueError(f"Invalid sha256 digest syntax for {filename!r}.")

    validate_signature_format(str(raw.get("signature", "")))

    inputs = _parse_inputs(raw.get("inputs", []))
    outputs = _parse_outputs(raw.get("outputs", []))
    verification = _parse_verification(raw.get("verification", []))
    tests = _parse_tests(raw.get("tests", []), frozenset(v.id for v in verification))
    budgets = _parse_budgets(raw.get("budgets"))
    provenance = _parse_provenance(raw.get("provenance"))
    return PackManifestV2Extras(
        inputs=inputs,
        outputs=outputs,
        verification=verification,
        tests=tests,
        budgets=budgets,
        provenance=provenance,
    )
