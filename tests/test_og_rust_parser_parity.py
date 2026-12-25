"""Parity tests comparing the pure-Rust ObjectGraph parser against Python."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hachi.og_engine.parser import OGFile, parse_og_file

REPO_ROOT = Path(__file__).resolve().parent.parent
NATIVE_DIR = REPO_ROOT / "native"
CONFORMANCE_DIR = REPO_ROOT / "spec" / "conformance"
SHIPPED_OG_ROOTS = (
    CONFORMANCE_DIR / "fixtures",
    REPO_ROOT / "src" / "hachi" / "default_skills",
    REPO_ROOT / "src" / "hachi" / "packs",
    REPO_ROOT / "tests" / "fixtures",
)


def _pinned_rust_channel() -> str | None:
    toolchain_file = NATIVE_DIR / "rust-toolchain.toml"
    if not toolchain_file.is_file():
        return None
    for line in toolchain_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("channel"):
            _, _, value = stripped.partition("=")
            return value.strip().strip('"').strip("'")
    return None


def _rust_env() -> dict[str, str]:
    env = os.environ.copy()
    candidates: list[Path] = []
    cargo_bin = shutil.which("cargo", path=env.get("PATH"))
    if cargo_bin:
        cargo_dir = Path(cargo_bin).resolve().parent.parent
        if cargo_dir.name == ".cargo":
            candidates.append(cargo_dir.parent)
    real_home = env.get("HACHI_PYTEST_REAL_HOME")
    if real_home and real_home != "1":
        candidates.append(Path(real_home))
    for home in candidates:
        rustup_dir = home / ".rustup"
        cargo_dir = home / ".cargo"
        if rustup_dir.is_dir():
            env.setdefault("RUSTUP_HOME", str(rustup_dir))
        if cargo_dir.is_dir():
            env.setdefault("CARGO_HOME", str(cargo_dir))
        if "RUSTUP_HOME" in env and "CARGO_HOME" in env:
            break
    return env


def _has_pinned_rust_toolchain(env: dict[str, str]) -> bool:
    if shutil.which("cargo", path=env.get("PATH")) is None:
        return False
    channel = _pinned_rust_channel()
    if channel is None:
        return True
    rustup = shutil.which("rustup", path=env.get("PATH"))
    if rustup is None:
        return True
    result = subprocess.run(
        [rustup, "toolchain", "list"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return False
    return any(line.startswith(channel) for line in result.stdout.splitlines())


@pytest.fixture(scope="module")
def rust_parity_driver() -> Path:
    """Return the compiled `og_parity_driver` binary, building it when Rust is available."""
    configured = os.environ.get("HACHI_OG_PARITY_BIN")
    if configured:
        binary = Path(configured)
        if not binary.is_file():
            pytest.fail(f"HACHI_OG_PARITY_BIN does not exist: {binary}")
        return binary

    env = _rust_env()
    if not _has_pinned_rust_toolchain(env):
        pytest.skip("Pinned Rust toolchain is not installed locally.")

    result = subprocess.run(
        [
            "cargo",
            "build",
            "--locked",
            "--manifest-path",
            str(NATIVE_DIR / "Cargo.toml"),
            "-p",
            "hachi-og-parser",
            "--bin",
            "og_parity_driver",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(
            f"Failed to build og_parity_driver:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )

    suffix = ".exe" if os.name == "nt" else ""
    binary = NATIVE_DIR / "target" / "debug" / f"og_parity_driver{suffix}"
    assert binary.is_file(), f"Expected parity driver at {binary}"
    return binary


def _run_rust_driver(driver: Path, records: list[tuple[str, str]]) -> list[dict[str, Any]]:
    payload_parts: list[bytes] = []
    for source_file, content in records:
        src_bytes = source_file.encode("utf-8")
        body_bytes = content.encode("utf-8")
        payload_parts.append(f"{len(src_bytes)}\t{len(body_bytes)}\n".encode("ascii"))
        payload_parts.append(src_bytes)
        payload_parts.append(body_bytes)

    result = subprocess.run(
        [str(driver)],
        input=b"".join(payload_parts),
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"og_parity_driver exited with {result.returncode}: "
        f"{result.stderr.decode('utf-8', errors='replace')}"
    )
    lines = result.stdout.decode("utf-8").splitlines()
    assert len(lines) == len(records), f"Expected {len(records)} responses, got {len(lines)}"
    return [json.loads(line) for line in lines]


def _assert_equal_with_nan(expected: Any, actual: Any, path: str = "$") -> None:
    if isinstance(expected, float) and isinstance(actual, (int, float)):
        actual_f = float(actual)
        if math.isnan(expected):
            assert math.isnan(actual_f), f"Mismatch at {path}: expected NaN, got {actual_f!r}"
        else:
            assert expected == actual_f, f"Mismatch at {path}: {expected!r} != {actual_f!r}"
        return
    if isinstance(expected, dict) and isinstance(actual, dict):
        assert list(expected.keys()) == list(actual.keys()), (
            f"Key mismatch at {path}: {list(expected.keys())!r} != {list(actual.keys())!r}"
        )
        for key in expected:
            _assert_equal_with_nan(expected[key], actual[key], f"{path}.{key}")
        return
    if isinstance(expected, list) and isinstance(actual, list):
        assert len(expected) == len(actual), (
            f"Length mismatch at {path}: {len(expected)} != {len(actual)}"
        )
        for idx, (exp_item, act_item) in enumerate(zip(expected, actual, strict=True)):
            _assert_equal_with_nan(exp_item, act_item, f"{path}[{idx}]")
        return
    assert expected == actual, f"Mismatch at {path}: {expected!r} != {actual!r}"


def _resolve_assertion_path(payload: dict[str, Any], dotted_path: str) -> Any:
    current: Any = payload
    for part in dotted_path.split("."):
        if "[" in part and part.endswith("]"):
            field, _, rest = part.partition("[")
            index = int(rest[:-1])
            current = current[field][index]
        else:
            current = current[part]
    return current


def _all_shipped_og_files() -> list[Path]:
    files: list[Path] = []
    for root in SHIPPED_OG_ROOTS:
        if root.is_dir():
            files.extend(sorted(root.rglob("*.og")))
    return files


def test_conformance_fixtures_match_python_and_spec_assertions(rust_parity_driver: Path) -> None:
    """Rust matches Python and passes every assertion in conformance.json."""
    spec = json.loads((CONFORMANCE_DIR / "conformance.json").read_text(encoding="utf-8"))
    fixtures = spec["fixtures"]
    assert fixtures

    records: list[tuple[str, str]] = []
    expected_dumps: list[dict[str, Any]] = []
    for entry in fixtures:
        fixture_path = CONFORMANCE_DIR / entry["file"]
        expected_dumps.append(parse_og_file(str(fixture_path)).model_dump())
        records.append((str(fixture_path), fixture_path.read_text(encoding="utf-8")))

    responses = _run_rust_driver(rust_parity_driver, records)
    for entry, expected, response in zip(fixtures, expected_dumps, responses, strict=True):
        assert response["ok"] is True, f"Rust failed on {entry['file']}: {response}"
        actual = response["file"]
        _assert_equal_with_nan(expected, actual, entry["file"])
        # Validate round-trip into Pydantic OGFile and every spec assertion.
        OGFile.model_validate(actual)
        for assertion in entry["assertions"]:
            value = _resolve_assertion_path(actual, assertion["path"])
            if "equals" in assertion:
                assert value == assertion["equals"], (
                    f"{entry['file']} {assertion['path']}: {value!r} != {assertion['equals']!r}"
                )
            if "contains" in assertion:
                needle = assertion["contains"]
                assert needle in value, (
                    f"{entry['file']} {assertion['path']}: {needle!r} not in {value!r}"
                )


def test_all_shipped_og_files_match_python(rust_parity_driver: Path) -> None:
    """Rust matches Python identically on every shipped .og file in the repo."""
    og_files = _all_shipped_og_files()
    assert len(og_files) >= 40

    records: list[tuple[str, str]] = []
    expected_dumps: list[dict[str, Any]] = []
    for path in og_files:
        expected_dumps.append(parse_og_file(str(path)).model_dump())
        records.append((str(path), path.read_bytes().decode("utf-8")))

    responses = _run_rust_driver(rust_parity_driver, records)
    for path, expected, response in zip(og_files, expected_dumps, responses, strict=True):
        assert response["ok"] is True, f"Rust failed on {path}: {response}"
        _assert_equal_with_nan(expected, response["file"], str(path.relative_to(REPO_ROOT)))


def test_unicode_and_line_endings_parity(rust_parity_driver: Path, tmp_path: Path) -> None:
    """Rust matches Python on Unicode text, whitespace, digits, and line endings."""
    cases: dict[str, bytes] = {
        "crlf_only.og": (
            b"::meta\r\n"
            b"  title: CRLF Skill\r\n"
            b"  version: 1.0.0\r\n"
            b"  min-agent-version: 0.3.0\r\n"
            b"\r\n"
            b"::index\r\n"
            b"  n1 | step | all | 0.9 | alpha, beta\r\n"
            b"\r\n"
            b"::node[n1]\r\n"
            b"->[:role=skill]\r\n"
            b"->[:keywords=alpha, beta]\r\n"
            b"::dense\r\n"
            b"line one\r\n"
            b"line two\r\n"
            b"::end\r\n"
        ),
        "cr_and_mixed.og": (
            b"::meta\r"
            b"  title: Mixed Endings\r\n"
            b"\r"
            b"::node[mix]\r"
            b"::full\r"
            b"first\rsecond\r\nthird\nfourth"
        ),
        "unicode_full.og": (
            "::meta\n"
            "\u00a0\u3000title: 日本語スキル 🚀 café\u0301\n"
            "  author: مرحبا\n"
            "  domain: テスト|🚀\n"
            "\n"
            "::index\n"
            "  ノード1 | skill | all | 0.85 | 検索, 🚀, café\u0301\n"
            "\n"
            "::schema\n"
            "  node-types = skill|rule\n"
            "  extra: 値\n"
            "\n"
            "::changelog\n"
            "  2026-01-01 | added | node[ノード1] | 初期追加 🎉\n"
            "\n"
            "::node[ ノード1 ]\n"
            "->[:role=skill]\n"
            "->[:scope=all]\n"
            "->[:keywords=検索, 🚀, café\u0301]\n"
            "->[:requires_auth=token_α, token_β]\n"
            "::dense\n"
            "# ─\n"
            "# ──\n"
            "# ════\n"
            "# ━━━━\n"
            "行1\u2028行2\u2029行3\u0085行4\n"
            "::steps\n"
            "1. First ASCII step\n"
            "٢. Arabic-Indic digit step\n"
            "３. Fullwidth digit step\n"
            "not numbered\n"
            "::code[lang=python]\n"
            "print('こんにちは 🌍')\n"
        ).encode("utf-8"),
        "meta_blank_lines_and_eof.og": (
            b"::meta\n\n   \n  title: After Blanks\n::schema\n  k: v\n::changelog"
        ),
    }

    records: list[tuple[str, str]] = []
    expected_dumps: list[dict[str, Any]] = []
    names = list(cases.keys())
    for name, raw_bytes in cases.items():
        path = tmp_path / name
        path.write_bytes(raw_bytes)
        expected_dumps.append(parse_og_file(str(path)).model_dump())
        # Pass the raw un-normalized UTF-8 bytes directly to Rust to prove line-ending parity.
        records.append((str(path), raw_bytes.decode("utf-8")))

    responses = _run_rust_driver(rust_parity_driver, records)
    for name, expected, response in zip(names, expected_dumps, responses, strict=True):
        assert response["ok"] is True, f"Rust failed on {name}: {response}"
        _assert_equal_with_nan(expected, response["file"], name)


def test_malformed_and_edge_syntax_parity(rust_parity_driver: Path, tmp_path: Path) -> None:
    """Rust matches Python on malformed documents, tricky edges, and block boundaries."""
    cases: dict[str, str] = {
        "empty.og": "",
        "garbage.og": "not an og file ::node[ unterminated\n::node[]\n",
        "bracket_in_node_name.og": "::node[]]\n::dense\ninside bracket node\n",
        "node_trailing_text.og": "::node[alpha] trailing text\n->[:role=rule]\n::dense\nhi\n",
        "duplicate_preamble.og": (
            "::meta\n  title: First\n::meta\n  title: Second\n::index\n"
            "  only_one_col\n"
            "  a | step\n"
            "  b | rule | admin | not_a_float | k1, , k2\n"
            "  c | concept | all | 0.7_5 | x\n"
            "  ::ignored_marker | step\n"
            "::changelog\n"
            "  too | short\n"
            "  2026-01-01 | added | node[a]\n"
            "  2026-01-02 | updated | node[b] | details\n"
        ),
        "index_floats_and_unicode_sep.og": (
            "::index\n"
            "  n_nan | step | all | NaN | k\n"
            "  n_inf | step | all | inf | k\n"
            "  n_ninf | step | all | -inf | k\n"
            "  n_dot | step | all | .5 | k\n"
            "  n_sci | step | all | 1e-2 | k\n"
            "\n"
            "prefix\u2028::node[not_a_node]\n"
            "::node[real_node]\n"
            "::dense inline first line\n"
            "  indented second line\n"
            "::code[lang=python] inline_tail\n"
            "    def f():\n"
            "        return 1\n"
        ),
        "edges_and_blocks.og": (
            "::node[tricky]\n"
            "->[:=a=b]\n"
            "->[:a=]b]\n"
            "->[:role=skill]\n"
            "->[:keywords=one, , two]\n"
            "->[:requires=dep1, dep2]\n"
            "->[:a=]\n"
            "::assertions\n"
            "check one\n"
            "::assertionfoo\n"
            "still assertion\n"
            "::schema-def\n"
            "ignored schema def content\n"
            "::notes\n"
            "plural note\n"
            "::examples\n"
            "plural example\n"
            "::tables\n"
            "a | b\n"
            "::configs\n"
            "key1 = val1\n"
            "key2: val2\n"
            "no_separator\n"
            "::code[python]\n"
            "falls back to text key\n"
            "::code[lang=rust]\n"
            "fn main() {}\n"
            "::code[lang=a lang=b]\n"
            "both stripped\n"
            "::list\n"
            "item 1\n"
            "item 2\n"
            "::edges\n"
            "->[:requires] other\n"
            "::reference\n"
            "url: https://example.com\n"
            "::traverse\n"
            "priority = high\n"
            "::tool\n"
            "name = demo\n"
            "::summary\n"
            "short summary\n"
            "::warning\n"
            "be careful\n"
            "::api\n"
            "endpoint = ignored_without_arg\n"
            "::api[unclosed\n"
            "endpoint = ignored_when_unclosed\n"
            "::api[valid_api]\n"
            "endpoint = https://example.com/v1\n"
            'schema = {"escaped": "{{{{{{{{{{{{{{{{{{{{{{{{{", '
            '"nan": NaN, "inf": Infinity, "ninf": -Infinity, '
            '"u": "\\uD800", "num": -0.5e+2}\n'
            'headers = {"X-Test": "ok"}\n'
            "::api[empty_method]\n"
            "endpoint = https://example.com/v2\n"
            "method =\n"
            "::end\n"
        ),
    }

    records: list[tuple[str, str]] = []
    expected_dumps: list[dict[str, Any]] = []
    names = list(cases.keys())
    for name, text in cases.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        expected_dumps.append(parse_og_file(str(path)).model_dump())
        records.append((str(path), text))

    responses = _run_rust_driver(rust_parity_driver, records)
    for name, expected, response in zip(names, expected_dumps, responses, strict=True):
        assert response["ok"] is True, f"Rust failed on {name}: {response}"
        _assert_equal_with_nan(expected, response["file"], name)


def test_failure_behavior_parity(rust_parity_driver: Path, tmp_path: Path) -> None:
    """Rust and Python reject the same invalid ::api blocks and depth violations."""
    deep_20 = "[" * 20 + "]" * 20
    deep_21 = "[" * 21 + "]" * 21

    # Exact depth 20 succeeds in both.
    ok_text = f"::node[ok]\n::api[a]\nendpoint = https://example.com\nschema = {deep_20}\n"
    ok_path = tmp_path / "depth20.og"
    ok_path.write_text(ok_text, encoding="utf-8")
    ok_expected = parse_og_file(str(ok_path)).model_dump()
    [ok_response] = _run_rust_driver(rust_parity_driver, [(str(ok_path), ok_text)])
    assert ok_response["ok"] is True
    _assert_equal_with_nan(ok_expected, ok_response["file"], "depth20.og")

    failing_cases: list[tuple[str, str, str]] = [
        (
            "missing_endpoint.og",
            "::node[n]\n::api[a]\nmethod = POST\n",
            "missing_api_endpoint",
        ),
        (
            "bad_schema_json.og",
            "::node[n]\n::api[a]\nendpoint = https://example.com\nschema = {bad\n",
            "invalid_api_json",
        ),
        (
            "trailing_comma.og",
            '::node[n]\n::api[a]\nendpoint = https://example.com\nschema = {"a": 1,}\n',
            "invalid_api_json",
        ),
        (
            "leading_zero.og",
            "::node[n]\n::api[a]\nendpoint = https://example.com\nschema = 01\n",
            "invalid_api_json",
        ),
        (
            "extra_data.og",
            "::node[n]\n::api[a]\nendpoint = https://example.com\nschema = {} []\n",
            "invalid_api_json",
        ),
        (
            "bad_headers_json.og",
            "::node[n]\n::api[a]\nendpoint = https://example.com\nheaders = {'a': 1}\n",
            "invalid_api_json",
        ),
        (
            "bad_number_plus.og",
            "::node[n]\n::api[a]\nendpoint = https://example.com\nschema = +1\n",
            "invalid_api_json",
        ),
        (
            "bad_number_trailing_dot.og",
            "::node[n]\n::api[a]\nendpoint = https://example.com\nschema = 1.\n",
            "invalid_api_json",
        ),
        (
            "bad_lowercase_nan.og",
            "::node[n]\n::api[a]\nendpoint = https://example.com\nschema = nan\n",
            "invalid_api_json",
        ),
        (
            "bad_control_char_in_string.og",
            '::node[n]\n::api[a]\nendpoint = https://example.com\nschema = "a\tb"\n',
            "invalid_api_json",
        ),
        (
            "bad_unicode_escape.og",
            '::node[n]\n::api[a]\nendpoint = https://example.com\nschema = "\\u123g"\n',
            "invalid_api_json",
        ),
        (
            "stray_closing_before_deep.og",
            "::node[n]\n::api[a]\nendpoint = https://example.com\nschema = "
            + ("}" * 9)
            + deep_21
            + "\n",
            "invalid_api_json",
        ),
        (
            "schema_depth_21.og",
            f"::node[n]\n::api[a]\nendpoint = https://example.com\nschema = {deep_21}\n",
            "json_depth_exceeded",
        ),
        (
            "headers_depth_21.og",
            f"::node[n]\n::api[a]\nendpoint = https://example.com\nheaders = {deep_21}\n",
            "json_depth_exceeded",
        ),
    ]

    records: list[tuple[str, str]] = []
    for name, text, _expected_kind in failing_cases:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError):
            parse_og_file(str(path))
        records.append((str(path), text))

    responses = _run_rust_driver(rust_parity_driver, records)
    for (name, _text, expected_kind), response in zip(failing_cases, responses, strict=True):
        assert response["ok"] is False, f"Rust unexpectedly accepted {name}"
        assert response["kind"] == expected_kind, (
            f"{name}: expected {expected_kind}, got {response}"
        )
        assert response["message"]


def test_node_limit_boundary_parity(rust_parity_driver: Path, tmp_path: Path) -> None:
    """Both parsers accept 10,000 nodes and reject 10,001 nodes."""
    at_limit = "".join(f"::node[n{i}]\n" for i in range(10_000))
    over_limit = at_limit + "::node[n10000]\n"

    ok_path = tmp_path / "nodes_10000.og"
    ok_path.write_text(at_limit, encoding="utf-8")
    over_path = tmp_path / "nodes_10001.og"
    over_path.write_text(over_limit, encoding="utf-8")

    expected_ok = parse_og_file(str(ok_path)).model_dump()
    with pytest.raises(ValueError, match="10000"):
        parse_og_file(str(over_path))

    responses = _run_rust_driver(
        rust_parity_driver,
        [(str(ok_path), at_limit), (str(over_path), over_limit)],
    )
    assert responses[0]["ok"] is True
    assert len(responses[0]["file"]["nodes"]) == 10_000
    _assert_equal_with_nan(expected_ok, responses[0]["file"], "nodes_10000.og")

    assert responses[1]["ok"] is False
    assert responses[1]["kind"] == "node_cap_exceeded"
    assert "10000" in responses[1]["message"]
