"""Run a command so that its process group ends in time and its output stays bounded.

``subprocess.run(..., timeout=...)`` kills only the direct child and buffers all output.
``run_contained`` starts the command in its own session, signals the whole group on a
timeout or when nobody waits for the command any more (:func:`commands_end_when`), and keeps
only the head and tail of each output stream.

Windows has no POSIX process groups, so the command runs inside a job object that is
terminated then, which stops the command and every process it started.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from contextvars import ContextVar
from ctypes import wintypes
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path
    from typing import IO

logger = logging.getLogger(__name__)

MAX_OUTPUT_BYTES = 256 * 1024  # per stream
_CHUNK_BYTES = 64 * 1024
_TERM_GRACE_SEC = 2.0
_READER_JOIN_SEC = 2.0
_STEP_SEC = 0.1  # How often a wait for a command looks whether anyone still needs it.

_is_unneeded: ContextVar[Callable[[], bool]] = ContextVar(
    "hachi.command_is_unneeded", default=lambda: False
)


@dataclass(frozen=True)
class ContainedResult:
    """Outcome of a contained command.

    ``timed_out`` is also true for a command that ended because nobody needed it any more.
    """

    stdout: str
    stderr: str
    returncode: int
    timed_out: bool


@contextlib.contextmanager
def commands_end_when(is_unneeded: Callable[[], bool]) -> Iterator[None]:
    """End each command that runs in this block, on this thread, once *is_unneeded* says so.

    A tool call that waits for another one to finish with a file ends its wait then, too.
    """
    token = _is_unneeded.set(is_unneeded)
    try:
        yield
    finally:
        _is_unneeded.reset(token)


def is_unneeded() -> bool:
    """Return whether nobody needs any more what runs on this thread."""
    return _is_unneeded.get()()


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
    is_unneeded = _is_unneeded.get()
    while (left := deadline - time.monotonic()) > 0 and not is_unneeded():
        try:
            proc.wait(timeout=min(left, _STEP_SEC))
        except subprocess.TimeoutExpired:
            continue
        _join(readers, min(left, _STEP_SEC))
        if not any(thread.is_alive() for thread in readers):
            return True
    return False


_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


@functools.cache
def _kernel32() -> ctypes.CDLL:
    """Load kernel32 once, declaring the argument types of every function used here."""
    if sys.platform != "win32":
        msg = "kernel32 exists only on Windows"
        raise RuntimeError(msg)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    k32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k32


def _set_kill_on_close(job: int, *, enabled: bool) -> bool:
    """Turn the job's kill-on-close limit on or off; return whether the call worked."""
    if sys.platform != "win32":
        return False

    class _Basic(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class _Io(ctypes.Structure):
        _fields_ = tuple(
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        )

    class _Extended(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", _Basic),
            ("IoInfo", _Io),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if enabled else 0
    info = _Extended()
    info.BasicLimitInformation.LimitFlags = flags
    return bool(
        _kernel32().SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
    )


def _create_job() -> int | None:
    """Create a Windows job that kills all its processes when its handle closes.

    A normal exit clears that limit first (see ``_close_job``). Returns None off Windows,
    or if the job cannot be set up, in which case the caller falls back to killing only
    the direct child.
    """
    if sys.platform != "win32":
        return None
    kernel32 = _kernel32()
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        logger.warning("Could not create a job object; a timeout will kill only the direct child")
        return None
    if not _set_kill_on_close(int(job), enabled=True):
        kernel32.CloseHandle(job)
        logger.warning("Could not configure the job object; killing only the direct child")
        return None
    return int(job)


def _assign_to_job(job: int, proc: subprocess.Popen[bytes]) -> bool:
    """Put the process in the job so everything it starts afterwards joins the job."""
    kernel32 = _kernel32()
    handle = getattr(proc, "_handle", None)  # the Popen's own process handle
    if handle is None:
        return False
    return bool(kernel32.AssignProcessToJobObject(job, int(handle)))


def _close_job(job: int, *, terminate: bool) -> None:
    """Close the job handle.

    With ``terminate``, kill everything still in the job first. Without it, clear the
    kill-on-close limit first, so a process the command left running keeps running.
    """
    kernel32 = _kernel32()
    if terminate:
        kernel32.TerminateJobObject(job, 1)
    elif not _set_kill_on_close(job, enabled=False):
        logger.warning("Could not clear the job limit; leftover processes will end")
    kernel32.CloseHandle(job)


def _kill_tree(proc: subprocess.Popen[bytes], job: int | None = None) -> None:
    """Stop the command and everything it started, then reap the direct child."""
    if sys.platform == "win32":
        if job is not None:
            _close_job(job, terminate=True)
        else:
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
    """Run ``argv`` without a shell, and kill its process group (or job) if it ends too late.

    On a normal exit nothing is killed on either platform: a process the command left
    running keeps running.
    """
    job = _create_job()
    try:
        proc = subprocess.Popen(
            list(argv),
            shell=False,
            cwd=cwd,
            env=None if env is None else dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            start_new_session=sys.platform != "win32",
        )
    except BaseException:
        if job is not None:
            _close_job(job, terminate=False)
        raise
    if job is not None and not _assign_to_job(job, proc):
        logger.warning("Could not assign the command to the job; killing only the direct child")
        _close_job(job, terminate=False)
        job = None
    out, err = _BoundedBuffer(max_output), _BoundedBuffer(max_output)
    pipes = ((proc.stdout, out), (proc.stderr, err))
    readers = [_start_reader(pipe, buffer) for pipe, buffer in pipes if pipe is not None]
    try:
        timed_out = not _finished(proc, readers, timeout)
        if timed_out:
            _kill_tree(proc, job)
            job = None
    except BaseException:
        _kill_tree(proc, job)
        job = None
        raise
    finally:
        if job is not None:
            _close_job(job, terminate=False)
        _join(readers, _READER_JOIN_SEC)
        if any(thread.is_alive() for thread in readers):
            logger.warning("A process outside the command's group still holds its output")
    return ContainedResult(out.text(), err.text(), proc.returncode, timed_out)
