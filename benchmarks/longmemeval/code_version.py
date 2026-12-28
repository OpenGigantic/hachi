"""Run the benchmark on another version of Hachi: a git revision, or a folder with its code.

Python loads ``hachi`` once per process, so the command starts itself again with the other
version's ``src`` first on the path. The benchmark's own code stays the same, which keeps
the questions, the reader, and the judge equal for every version.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from pathlib import Path

import hachi.core
from hachi.core.errors import HachiError

_REPO = Path(__file__).resolve().parents[2]


class UnknownVersionError(HachiError):
    """The version to measure is neither a git revision nor a folder with Hachi's code."""

    def __init__(self, version: str) -> None:
        """Create the error.

        Args:
            version: What was asked for.
        """
        super().__init__(
            f"{version!r} is neither a git revision nor a folder with src/hachi",
            code="benchmark.version",
        )


def source_root() -> Path:
    """Return the ``src`` folder that this process loaded Hachi from."""
    return Path(hachi.core.__file__).resolve().parents[2]


def find_source(version: str, exports: Path) -> tuple[str, Path]:
    """Find the code of a version, and export it from git when it's a revision.

    A revision is fixed. A folder is read as it is now, with its uncommitted changes.

    Args:
        version: A folder with ``src/hachi``, or a git revision of this repository.
        exports: Where exported revisions are kept.

    Returns:
        A name for the results, and the ``src`` folder.

    Raises:
        UnknownVersionError: When it is neither.
    """
    folder = Path(version).expanduser()
    if (folder / "src" / "hachi").is_dir():
        return str(folder.resolve()), (folder / "src").resolve()
    try:
        commit = _git("rev-parse", "--verify", "--end-of-options", f"{version}^{{commit}}")
    except subprocess.CalledProcessError as exc:
        raise UnknownVersionError(version) from exc
    name = commit.decode().strip()[:12]
    target = exports / name
    if not target.exists():
        exports.mkdir(parents=True, exist_ok=True)
        # Extract next to the target and rename, so an interrupted export is never used.
        with tempfile.TemporaryDirectory(dir=exports) as scratch:
            unfinished = Path(scratch) / name
            with tarfile.open(fileobj=io.BytesIO(_git("archive", name, "src"))) as archive:
                archive.extractall(unfinished, filter="data")
            unfinished.rename(target)
    return name, (target / "src").resolve()


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=_REPO, capture_output=True, check=True).stdout


def rerun_with(source: Path, argv: Sequence[str]) -> int:
    """Run this command again in a process that loads Hachi from ``source``.

    Args:
        source: The ``src`` folder of the version to measure.
        argv: The arguments of the command.

    Returns:
        The exit code.

    Raises:
        RuntimeError: When this process is that rerun, and still loaded another Hachi.
    """
    path = os.pathsep.join([str(source), str(_REPO)])
    if os.environ.get("PYTHONPATH") == path:
        raise RuntimeError(f"Python loads Hachi from {source_root()} instead of {source}")
    command = [sys.executable, "-m", "benchmarks.longmemeval", *argv]
    return subprocess.run(command, env=os.environ | {"PYTHONPATH": path}, check=False).returncode
