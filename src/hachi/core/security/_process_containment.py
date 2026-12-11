"""Run a command so that a timeout stops its process group and output stays bounded.

``subprocess.run(..., timeout=...)`` kills only the direct child and buffers all output.
``run_contained`` starts the command in its own session, signals the whole group on
timeout, and keeps only the head and tail of each output stream.

Windows has no POSIX process groups, so a timeout there kills only the direct child.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path
    from typing import IO

logger = logging.getLogger(__name__)

MAX_OUTPUT_BYTES = 256 * 1024  # per stream
_CHUNK_BYTES = 64 * 1024
_TERM_GRACE_SEC = 2.0
_READER_JOIN_SEC = 2.0


@dataclass(frozen=True)
class ContainedResult:
    """Outcome of a contained command."""

    stdout: str
    stderr: str
    returncode: int
    timed_out: bool


class _BoundedBuffer:
    """Keeps the head and the tail of a byte stream and counts what it dropped."""

    def __init__(self, limit: int) -> None:
        self._half = max(limit // 2, 1)
        self._head = bytearray()
        self._tail = bytearray()
        self._dropped = 0
        self._lock = threading.Lock()

    def feed(self, chunk: bytes) -> None:
        """Add a chunk, discarding the middle once the limit is reached."""
        with self._lock:
            room = self._half - len(self._head)
            if room > 0:
                self._head += chunk[:room]
                chunk = chunk[room:]
            self._tail += chunk
            excess = len(self._tail) - self._half
            if excess > 0:
                del self._tail[:excess]
                self._dropped += excess

    def text(self) -> str:
        """Return the kept output as text, marking where bytes were dropped."""
        with self._lock:
            data = bytes(self._head)
            if self._dropped:
                data += f"\n[... {self._dropped} bytes truncated ...]\n".encode()
            data += bytes(self._tail)
        text = data.decode("utf-8", errors="replace")
        return text.replace("\r\n", "\n").replace("\r", "\n")


def _drain(stream: IO[bytes], buffer: _BoundedBuffer) -> None:
    """Read a pipe until EOF so the child never blocks on a full pipe."""
    try:
        with stream:
            while chunk := stream.read(_CHUNK_BYTES):
                buffer.feed(chunk)
    except (OSError, ValueError):
        logger.debug("Stopped reading command output early", exc_info=True)


def _start_reader(stream: IO[bytes], buffer: _BoundedBuffer) -> threading.Thread:
    thread = threading.Thread(target=_drain, args=(stream, buffer), daemon=True)
    thread.start()
    return thread


def _join(readers: list[threading.Thread], seconds: float) -> None:
    """Join all readers within one shared time budget."""
    deadline = time.monotonic() + seconds
    for thread in readers:
        thread.join(max(deadline - time.monotonic(), 0))


def _finished(
    proc: subprocess.Popen[bytes], readers: list[threading.Thread], timeout: float
) -> bool:
    """Return True if the command exits and closes its pipes within ``timeout``."""
    deadline = time.monotonic() + timeout
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return False
    _join(readers, deadline - time.monotonic())
    return not any(thread.is_alive() for thread in readers)


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Stop the command and its process group, then reap the direct child."""
    if sys.platform == "win32":
        proc.kill()
        proc.wait()
        return
    # A missing group means everything already exited, which is what we want.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGTERM)
    # Still running after the grace period is expected; SIGKILL follows.
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=_TERM_GRACE_SEC)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def run_contained(
    argv: Sequence[str],
    *,
    cwd: str | Path,
    timeout: float,
    env: Mapping[str, str] | None = None,
    max_output: int = MAX_OUTPUT_BYTES,
) -> ContainedResult:
    """Run ``argv`` without a shell and kill its process group on timeout."""
    proc = subprocess.Popen(
        list(argv),
        shell=False,
        cwd=cwd,
        env=None if env is None else dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
    )
    out, err = _BoundedBuffer(max_output), _BoundedBuffer(max_output)
    pipes = ((proc.stdout, out), (proc.stderr, err))
    readers = [_start_reader(pipe, buffer) for pipe, buffer in pipes if pipe is not None]
    try:
        timed_out = not _finished(proc, readers, timeout)
        if timed_out:
            _kill_tree(proc)
    except BaseException:
        _kill_tree(proc)
        raise
    finally:
        _join(readers, _READER_JOIN_SEC)
        if any(thread.is_alive() for thread in readers):
            logger.warning("A process outside the command's group still holds its output")
    return ContainedResult(out.text(), err.text(), proc.returncode, timed_out)
