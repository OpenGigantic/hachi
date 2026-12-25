"""Verify installed Hachi wheels from outside the checkout."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import sysconfig
from importlib import import_module, machinery, metadata, util
from itertools import product
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Protocol, TypeVar

if __package__:
    from scripts.verify_native_og import (
        ParserBenchmark,
        compare_og_parsers,
        measure_og_parser_binding,
    )
else:
    from verify_native_og import (
        ParserBenchmark,
        compare_og_parsers,
        measure_og_parser_binding,
    )

if TYPE_CHECKING:
    from collections.abc import Iterable
    from types import ModuleType

    from hachi.core.agent import ModelResponseAction, TurnDecisionRuntime
    from hachi.core.eval import ReplayCase

_NATIVE_MODULE = "hachi_native"
_NATIVE_DIST = "hachi-og-native"
_HOST_ONLY_ERROR = (
    "This is the host-only check. Use --native when hachi_native or hachi-og-native is present."
)
_COMMAND_TIMEOUT = 60
_REQUIRED_LICENSES = ("LICENSE", "NOTICE")
_STOP_REASONS = (
    None,
    "",
    "end_turn",
    "stop",
    "tool_use",
    "max_tokens",
    "length",
    "LENGTH",
    " length",
    "未知",
    "length\x00",
    "length\n",
    "\ud800",
    "\ud800length",
)
_Decision = TypeVar("_Decision", covariant=True)


class _ChooseAction(Protocol[_Decision]):
    def __call__(
        self, *, has_text: bool, has_tool_calls: bool, stop_reason: str | None
    ) -> _Decision: ...


def parity_inputs() -> list[tuple[bool, bool, str | None]]:
    """Collect edge cases and every scripted response from the default replay suite.

    Returns:
        Tuples of text presence, tool call presence, and stop reason.
    """
    from hachi.core.eval import DEFAULT_REPLAY_SUITE

    replay_inputs = [
        (bool(response.content), bool(response.tool_calls), response.stop_reason)
        for case in DEFAULT_REPLAY_SUITE
        for response in case.llm_script
    ]
    return [*product((False, True), (False, True), _STOP_REASONS), *replay_inputs]


def compare_decisions(
    choose_python: _ChooseAction[ModelResponseAction], choose_native: _ChooseAction[str]
) -> int:
    """Compare the Python and native actions for every parity input.

    Args:
        choose_python: The reference implementation returning a Python action.
        choose_native: The implementation under test returning an action string.

    Returns:
        The number of inputs compared.

    Raises:
        RuntimeError: If the implementations disagree on any input.
    """
    inputs = parity_inputs()
    for has_text, has_tool_calls, stop_reason in inputs:
        expected = choose_python(
            has_text=has_text, has_tool_calls=has_tool_calls, stop_reason=stop_reason
        ).value
        actual = choose_native(
            has_text=has_text, has_tool_calls=has_tool_calls, stop_reason=stop_reason
        )
        if expected != actual:
            raise RuntimeError(
                f"Action mismatch for has_text={has_text}, has_tool_calls={has_tool_calls}, "
                f"stop_reason={stop_reason!r}: Python returned {expected!r}, "
                f"native returned {actual!r}."
            )
    return len(inputs)


def parity_replay_cases() -> list[ReplayCase]:
    """Return the scripted suite plus output-limit traces for backend parity.

    Returns:
        Replay cases covering the default corpus and every stop-reason branch.
    """
    from hachi.core.eval import DEFAULT_REPLAY_SUITE, EvalCase, ReplayCase, ToolSpec
    from hachi.core.llm import LLMResponse, ToolCall

    def _limit_tool(**_kwargs: object) -> str:
        return "limit result"

    return [
        *DEFAULT_REPLAY_SUITE,
        ReplayCase(
            case=EvalCase(name="parity_truncated_max_tokens", user_input="Give a long answer."),
            llm_script=[LLMResponse(content="partial answer", stop_reason="max_tokens")],
        ),
        ReplayCase(
            case=EvalCase(name="parity_truncated_length", user_input="Give a long answer."),
            llm_script=[LLMResponse(content="partial answer", stop_reason="length")],
        ),
        ReplayCase(
            case=EvalCase(name="parity_empty_at_length", user_input="Return nothing."),
            llm_script=[LLMResponse(content="", stop_reason="length")],
        ),
        ReplayCase(
            case=EvalCase(name="parity_tool_call_at_max_tokens", user_input="Call the limit tool."),
            llm_script=[
                LLMResponse(
                    content="",
                    stop_reason="max_tokens",
                    tool_calls=[ToolCall(id="tc-limit-1", name="limit_tool", input={})],
                ),
                LLMResponse(content="finished after tool"),
            ],
            tools=[ToolSpec(name="limit_tool", callable=_limit_tool)],
        ),
    ]


def compare_turn_boundaries(
    python_runtime: TurnDecisionRuntime, native_runtime: TurnDecisionRuntime
) -> int:
    """Compare Python and native per-turn boundary states across edge cases.

    Returns:
        Number of boundary checks compared.

    Raises:
        RuntimeError: If Python and native disagree on any boundary decision.
    """
    from hachi.core.agent import TurnBoundaryLimits

    checks = 0
    for max_iterations in (-1, 0, 1, 3):
        limits = TurnBoundaryLimits(max_iterations=max_iterations)
        py_state = python_runtime.create_turn_boundaries(limits)
        na_state = native_runtime.create_turn_boundaries(limits)
        for _ in range(max(max_iterations, 0) + 2):
            py_act = py_state.begin_iteration()
            na_act = na_state.begin_iteration()
            if py_act is not na_act or py_state.iterations != na_state.iterations:
                raise RuntimeError(
                    f"Iteration boundary mismatch (max_iterations={max_iterations}): "
                    f"Python=({py_act}, {py_state.iterations}), "
                    f"native=({na_act}, {na_state.iterations})."
                )
            checks += 1

    budget_limits = TurnBoundaryLimits(
        max_iterations=5,
        max_tokens=1_000,
        max_cost_usd=1.0,
        token_safety_ceiling=500,
        max_tokens_per_turn=300,
        max_cost_per_turn=0.25,
        turn_tokens_start=100,
        turn_cost_start=0.125,
    )
    py_budget = python_runtime.create_turn_boundaries(budget_limits)
    na_budget = native_runtime.create_turn_boundaries(budget_limits)

    pre_cases = (
        (False, 999_999, 0, 999.0, 999_999),
        (True, 0, 0, 0.0, 0),
        (True, 1_000, 0, 5.0, 0),
        (True, 999, 0, 1.0, 0),
        (True, 900, 600, 0.2, 100),
        (True, 900, 600, 0.2, 200),
        (True, 400, 0, float("nan"), 99),
        (True, 400, 0, float("nan"), 100),
    )
    for has_tracker, total_tok, cache_read, cost_usd, next_max in pre_cases:
        py_pre = py_budget.check_pre_model_budget(
            has_cost_tracker=has_tracker,
            total_tokens=total_tok,
            cache_read_tokens=cache_read,
            estimated_cost_usd=cost_usd,
            next_call_max_tokens=next_max,
        )
        na_pre = na_budget.check_pre_model_budget(
            has_cost_tracker=has_tracker,
            total_tokens=total_tok,
            cache_read_tokens=cache_read,
            estimated_cost_usd=cost_usd,
            next_call_max_tokens=next_max,
        )
        if py_pre is not na_pre:
            case = (has_tracker, total_tok, cache_read, cost_usd, next_max)
            raise RuntimeError(
                f"Pre-model budget mismatch for {case!r}: Python={py_pre}, native={na_pre}."
            )
        checks += 1

    post_cases = (
        (False, 999_999, 999.0),
        (True, 100, 0.125),
        (True, 399, 0.365),
        (True, 400, 1.0),
        (True, 399, 0.375),
        (True, 399, float("nan")),
    )
    for has_tracker, total_tok, cost_usd in post_cases:
        py_post = py_budget.check_post_model_budget(
            has_cost_tracker=has_tracker,
            total_tokens=total_tok,
            estimated_cost_usd=cost_usd,
        )
        na_post = na_budget.check_post_model_budget(
            has_cost_tracker=has_tracker,
            total_tokens=total_tok,
            estimated_cost_usd=cost_usd,
        )
        if py_post is not na_post:
            raise RuntimeError(
                f"Post-model budget mismatch for {(has_tracker, total_tok, cost_usd)!r}: "
                f"Python={py_post}, native={na_post}."
            )
        checks += 1

    for wall_deadline in (None, 100.0):
        int_limits = TurnBoundaryLimits(max_iterations=3, wall_deadline=wall_deadline)
        py_int = python_runtime.create_turn_boundaries(int_limits)
        na_int = native_runtime.create_turn_boundaries(int_limits)
        for cancelled, now in (
            (False, 0.0),
            (False, 99.999),
            (False, 100.0),
            (False, 150.0),
            (False, float("nan")),
            (True, 0.0),
            (True, 100.0),
            (True, 150.0),
            (True, float("nan")),
        ):
            py_act = py_int.check_interrupt(cancelled=cancelled, now_monotonic=now)
            na_act = na_int.check_interrupt(cancelled=cancelled, now_monotonic=now)
            if py_act is not na_act:
                case = (wall_deadline, cancelled, now)
                raise RuntimeError(
                    f"Interrupt mismatch for {case!r}: Python={py_act}, native={na_act}."
                )
            checks += 1

    return checks


def compare_replay_suite(
    python_runtime: TurnDecisionRuntime, native_runtime: TurnDecisionRuntime
) -> int:
    """Compare captured replay traces for the Python and native runtimes.

    Args:
        python_runtime: Reference turn decision runtime.
        native_runtime: Candidate turn decision runtime under test.

    Returns:
        The number of replay cases compared.

    Raises:
        RuntimeError: If any replay case produces a divergent trace.
    """
    from hachi.core.eval import capture_replay_trace, compare_replay_traces

    cases = parity_replay_cases()
    for replay in cases:
        reference = capture_replay_trace(replay, decision_runtime=python_runtime)
        candidate = capture_replay_trace(replay, decision_runtime=native_runtime)
        differences = compare_replay_traces(reference, candidate)
        if differences:
            raise RuntimeError(
                f"Replay trace mismatch for {replay.case.name}: {', '.join(differences)}."
            )
    return len(cases)


def require_distribution_path(path: Path, root: Path) -> None:
    """Require a resolved module path to be inside its distribution root.

    Args:
        path: The module file to check.
        root: The installed distribution root.

    Raises:
        RuntimeError: If the file resolves outside the root.
    """
    resolved_path = path.resolve()
    resolved_root = root.resolve()
    if not resolved_path.is_relative_to(resolved_root):
        raise RuntimeError(f"{resolved_path} is outside the distribution root {resolved_root}.")


def require_recorded_path(path: Path, recorded: Iterable[Path]) -> None:
    """Require a module path to be listed in its distribution's record.

    Args:
        path: The module file to check.
        recorded: File paths recorded by the installed distribution.

    Raises:
        RuntimeError: If the path is not in the record.
    """
    resolved = path.resolve()
    if not any(item.resolve() == resolved for item in recorded):
        raise RuntimeError(f"{resolved} is not listed in the distribution record.")


def missing_license_files(recorded: Iterable[object]) -> list[str]:
    """Return license files missing from a distribution record.

    Args:
        recorded: The distribution's recorded file entries.

    Returns:
        Missing file names from ``LICENSE`` and ``NOTICE``.
    """
    suffixes = {PurePosixPath(str(item)).parts[-2:] for item in recorded}
    return [name for name in _REQUIRED_LICENSES if ("licenses", name) not in suffixes]


def _verify_module_origin(module: ModuleType, distribution_name: str) -> None:
    path = getattr(module, "__file__", None)
    if path is None:
        raise RuntimeError(f"{module.__name__} has no module file to verify.")
    try:
        distribution = metadata.distribution(distribution_name)
    except metadata.PackageNotFoundError as exc:
        raise RuntimeError(f"Install the {distribution_name} wheel before verifying it.") from exc
    module_path = Path(path)
    require_distribution_path(module_path, Path(distribution.locate_file("")))
    recorded = [Path(distribution.locate_file(item)) for item in (distribution.files or ())]
    require_recorded_path(module_path, recorded)


def _verify_host(*, native: bool) -> None:
    _verify_module_origin(import_module("hachi.cli.main"), "hachi-og")
    if _NATIVE_MODULE in sys.modules:
        if native:
            raise RuntimeError("hachi_native was loaded before the explicit native import.")
        raise RuntimeError(_HOST_ONLY_ERROR)
    if not native:
        _require_native_absent()


def _require_native_absent() -> None:
    if util.find_spec(_NATIVE_MODULE) is not None:
        raise RuntimeError(_HOST_ONLY_ERROR)
    try:
        metadata.distribution(_NATIVE_DIST)
    except metadata.PackageNotFoundError:
        return
    raise RuntimeError(_HOST_ONLY_ERROR)


def _verify_native_export(name: str, obj: object, expected_binding: ModuleType) -> None:
    if getattr(expected_binding, name, None) is not obj:
        raise RuntimeError(
            f"Native export {name!r} ({obj!r}) did not come from compiled extension "
            f"{expected_binding.__name__!r}."
        )


def _verify_native() -> tuple[int, int, int, int, ParserBenchmark]:
    try:
        native = import_module(_NATIVE_MODULE)
    except ImportError as exc:
        raise RuntimeError(
            "Install the hachi-og-native wheel for this interpreter, or run without --native."
        ) from exc
    choose_native = native.choose_model_response_action
    boundaries_native = native.TurnBoundaryState
    parse_og_native = native.parse_og_str
    binding = import_module(choose_native.__module__)
    spec = binding.__spec__
    if spec is None or not isinstance(spec.loader, machinery.ExtensionFileLoader):
        raise RuntimeError(f"{binding.__name__} did not load as a compiled extension.")
    _verify_native_export("TurnBoundaryState", boundaries_native, binding)
    _verify_native_export("parse_og_str", parse_og_native, binding)
    _verify_module_origin(binding, _NATIVE_DIST)
    distribution = metadata.distribution(_NATIVE_DIST)
    missing = missing_license_files(distribution.files or ())
    if missing:
        raise RuntimeError(
            f"The {_NATIVE_DIST} wheel is missing license files: {', '.join(missing)}."
        )

    from hachi.core.agent import (
        choose_model_response_action,
        default_turn_decision_runtime,
        resolve_turn_decision_runtime,
    )

    decision_count = compare_decisions(choose_model_response_action, choose_native)
    python_runtime = default_turn_decision_runtime()
    native_runtime = resolve_turn_decision_runtime("native")
    boundary_count = compare_turn_boundaries(python_runtime, native_runtime)
    trace_count = compare_replay_suite(python_runtime, native_runtime)
    og_valid, og_failures = compare_og_parsers(parse_og_native)
    og_bench = measure_og_parser_binding(parse_og_native, repetitions=3)
    return decision_count + boundary_count, trace_count, og_valid, og_failures, og_bench


def _check_command(
    command: list[str], expected: tuple[str, ...], *, cwd: Path, env: dict[str, str]
) -> str:
    label = " ".join(["hachi", *command[1:]])
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_COMMAND_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"{label} timed out after {_COMMAND_TIMEOUT}s.\nstderr: {exc.stderr!r}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"Could not run {label}: {exc}") from exc
    if result.returncode != 0:
        failure = f"exited with code {result.returncode}"
    elif missing := [marker for marker in expected if marker not in result.stdout]:
        failure = f"did not print {missing!r}"
    else:
        return result.stdout
    raise RuntimeError(f"{label} {failure}.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}")


def console_script_path(scripts_dir: Path, *, windows: bool) -> Path:
    """Return the installed console script path for the current interpreter.

    Args:
        scripts_dir: The interpreter's script directory.
        windows: Whether the environment uses the Windows ``Scripts`` layout.

    Returns:
        The resolved console script path.

    Raises:
        RuntimeError: If the console script is missing.
    """
    candidate = scripts_dir / ("hachi.exe" if windows else "hachi")
    if not candidate.is_file():
        raise RuntimeError(f"The installed hachi console script was not found at {candidate}.")
    return candidate.resolve()


def _doctor_turn_decision_backend(executable: str, *, cwd: Path, env: dict[str, str]) -> str:
    stdout = _check_command([executable, "doctor", "--json"], (), cwd=cwd, env=env)
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"hachi doctor --json returned invalid JSON: {exc}\nstdout:\n{stdout}"
        ) from exc
    value = payload.get("turn_decision_backend") if isinstance(payload, dict) else None
    if not isinstance(value, str):
        raise RuntimeError(
            f"hachi doctor --json did not report a string turn_decision_backend: {payload!r}"
        )
    return value


def _verify_host_only_native_rejection() -> None:
    from hachi.core.agent import resolve_turn_decision_runtime
    from hachi.core.errors import ConfigError

    try:
        resolve_turn_decision_runtime("native")
    except ConfigError as exc:
        if "HACHI_TURN_DECISION_BACKEND=python" not in str(exc):
            raise RuntimeError(
                "resolve_turn_decision_runtime('native') raised ConfigError without "
                f"opt-off guidance: {exc}"
            ) from exc
        return
    raise RuntimeError(
        "resolve_turn_decision_runtime('native') unexpectedly succeeded on a host-only install."
    )


def _installed_settings_path(*, cwd: Path, env: dict[str, str]) -> Path:
    """Return the settings.toml path resolved by the installed Hachi package."""
    script = (
        "from hachi.core.config import get_hachi_paths; print(get_hachi_paths().global_config_toml)"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=cwd,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_COMMAND_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Could not resolve the installed settings path: {exc}") from exc
    if result.returncode != 0:
        raise RuntimeError(
            "Could not resolve the installed settings path.\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return Path(result.stdout.strip())


def _verify_product(*, native: bool) -> None:
    executable = str(
        console_script_path(Path(sysconfig.get_path("scripts")), windows=os.name == "nt")
    )

    with TemporaryDirectory(prefix="hachi-verify-") as temporary:
        root = Path(temporary)
        directories = {
            "HOME": root / "home",
            "USERPROFILE": root / "home",
            "XDG_CONFIG_HOME": root / "config",
            "XDG_DATA_HOME": root / "data",
            "XDG_CACHE_HOME": root / "cache",
            "XDG_STATE_HOME": root / "state",
            "WIN_PD_OVERRIDE_APPDATA": root / "roaming",
            "WIN_PD_OVERRIDE_LOCAL_APPDATA": root / "local",
        }
        cwd = root / "work"
        for directory in {*directories.values(), cwd}:
            directory.mkdir()
        env = os.environ.copy()  # standard: ignore[env] environment for the console script
        env.pop("PYTHONPATH", None)
        env.pop("HACHI_TURN_DECISION_BACKEND", None)
        env.update({key: str(path) for key, path in directories.items()})
        env["HACHI_DISABLE_DOTENV_AUTOLOAD"] = "1"
        env["HACHI_SECRET_STORE"] = ""
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
        env_native = env | {"HACHI_TURN_DECISION_BACKEND": "native"}
        env_python = env | {"HACHI_TURN_DECISION_BACKEND": "python"}

        _check_command([executable, "--version"], ("hachi",), cwd=cwd, env=env)
        _check_command([executable, "quickstart", "--help"], ("Usage:",), cwd=cwd, env=env)
        _check_command([executable, "eval", "run"], ("0 failed", "passed"), cwd=cwd, env=env)

        default_backend = _doctor_turn_decision_backend(executable, cwd=cwd, env=env)
        if default_backend != "python":
            raise RuntimeError(
                f"Expected default turn_decision_backend 'python', got {default_backend!r}."
            )

        if native:
            native_backend = _doctor_turn_decision_backend(executable, cwd=cwd, env=env_native)
            if native_backend != "native":
                raise RuntimeError(
                    f"Expected native turn_decision_backend 'native', got {native_backend!r}."
                )
            settings_path = _installed_settings_path(cwd=cwd, env=env)
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(
                '[runtime]\nturn_decision_backend = "native"\n', encoding="utf-8"
            )
            toml_backend = _doctor_turn_decision_backend(executable, cwd=cwd, env=env)
            if toml_backend != "native":
                raise RuntimeError(
                    f"Expected TOML turn_decision_backend 'native', got {toml_backend!r}."
                )
            python_backend = _doctor_turn_decision_backend(executable, cwd=cwd, env=env_python)
            if python_backend != "python":
                raise RuntimeError(
                    f"Expected env turn_decision_backend 'python', got {python_backend!r}."
                )
        else:
            native_backend = _doctor_turn_decision_backend(executable, cwd=cwd, env=env_native)
            if not native_backend.startswith("native (unavailable") or (
                "HACHI_TURN_DECISION_BACKEND=python" not in native_backend
            ):
                raise RuntimeError(
                    "Expected unavailable native turn_decision_backend with opt-off guidance, "
                    f"got {native_backend!r}."
                )
            _verify_host_only_native_rejection()


def main(argv: list[str] | None = None) -> int:
    """Verify the host wheel and any requested native or console script checks.

    Args:
        argv: Arguments to parse, or None to read them from the command line.

    Returns:
        Zero if every requested check passes.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true", help="Verify the installed native wheel.")
    parser.add_argument("--product", action="store_true", help="Run the installed hachi commands.")
    args = parser.parse_args(argv)
    # The CLI loads .env during import, so disable that before importing it.
    os.environ["HACHI_DISABLE_DOTENV_AUTOLOAD"] = "1"

    _verify_host(native=args.native)
    summary = ["host wheel"]
    if args.native:
        decision_count, trace_count, og_valid, og_failures, og_bench = _verify_native()
        summary.append(
            f"native wheel ({decision_count} parity inputs, {trace_count} replay traces, "
            f"{og_valid} og parity cases, {og_failures} og failure cases; "
            f"og corpus {og_bench.corpus_files} files median: "
            f"python={og_bench.python_median_ms:.2f}ms, "
            f"native_dict={og_bench.native_dict_median_ms:.2f}ms, "
            f"native_model={og_bench.native_model_median_ms:.2f}ms, "
            f"model_conv={og_bench.model_conversion_ms:.2f}ms)"
        )
    if args.product:
        _verify_product(native=args.native)
        summary.append("console script")
    print(f"Verified: {', '.join(summary)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
