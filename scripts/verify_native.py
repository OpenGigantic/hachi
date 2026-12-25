"""Verify installed Hachi wheels from outside the checkout."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import sysconfig
from importlib import import_module, machinery, metadata, util
from itertools import product
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Protocol, TypeVar

if TYPE_CHECKING:
    from collections.abc import Iterable
    from types import ModuleType

    from hachi.core.agent import ModelResponseAction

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


def _verify_native() -> int:
    try:
        native = import_module(_NATIVE_MODULE)
    except ImportError as exc:
        raise RuntimeError(
            "Install the hachi-og-native wheel for this interpreter, or run without --native."
        ) from exc
    choose_native = native.choose_model_response_action
    binding = import_module(choose_native.__module__)
    spec = binding.__spec__
    if spec is None or not isinstance(spec.loader, machinery.ExtensionFileLoader):
        raise RuntimeError(f"{binding.__name__} did not load as a compiled extension.")
    _verify_module_origin(binding, _NATIVE_DIST)
    distribution = metadata.distribution(_NATIVE_DIST)
    missing = missing_license_files(distribution.files or ())
    if missing:
        raise RuntimeError(
            f"The {_NATIVE_DIST} wheel is missing license files: {', '.join(missing)}."
        )

    from hachi.core.agent import choose_model_response_action

    return compare_decisions(choose_model_response_action, choose_native)


def _check_command(
    command: list[str], expected: tuple[str, ...], *, cwd: Path, env: dict[str, str]
) -> None:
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
        return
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


def _verify_product() -> None:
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
        env.update({key: str(path) for key, path in directories.items()})
        env["HACHI_DISABLE_DOTENV_AUTOLOAD"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        _check_command([executable, "--version"], ("hachi",), cwd=cwd, env=env)
        _check_command([executable, "quickstart", "--help"], ("Usage:",), cwd=cwd, env=env)
        _check_command([executable, "eval", "run"], ("0 failed", "passed"), cwd=cwd, env=env)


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
        summary.append(f"native wheel ({_verify_native()} parity inputs)")
    if args.product:
        _verify_product()
        summary.append("console script")
    print(f"Verified: {', '.join(summary)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
