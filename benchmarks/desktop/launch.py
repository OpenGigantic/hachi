"""Start programs in a home of their own, each responsible for itself."""

from __future__ import annotations

import ctypes
import os
import signal
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_STOP_TIMEOUT_S = 15.0
_POLL_S = 0.05
_NEW_SESSION = 0x0400
_CLOSE_OTHER_FILES = 0x4000


@dataclass(frozen=True, slots=True)
class Program:
    """A program that this benchmark started, itself or through the app."""

    pid: int

    def has_ended(self) -> bool:
        """Say whether the program has ended, and let macOS forget it if so."""
        try:
            return os.waitpid(self.pid, os.WNOHANG)[0] == self.pid
        except ChildProcessError:
            return not _exists(self.pid)

    def wait(self, timeout_s: float) -> bool:
        """Wait for the program to end, and say whether it did in time."""
        deadline = time.monotonic() + timeout_s
        while not self.has_ended():
            if time.monotonic() > deadline:
                return False
            time.sleep(_POLL_S)
        return True

    def stop(self) -> None:
        """Ask the program to quit, and end it if it doesn't in time."""
        if self.has_ended():
            return
        os.kill(self.pid, signal.SIGTERM)
        if not self.wait(_STOP_TIMEOUT_S):
            os.kill(self.pid, signal.SIGKILL)
            self.wait(_STOP_TIMEOUT_S)


def spawn(arguments: Sequence[str | Path], environment: Mapping[str, str], log: Path) -> Program:
    """Start a program as Finder would: macOS holds it responsible for its own helpers.

    `subprocess` can't do this. A program that it starts is the responsibility of the terminal,
    and nothing then tells the program's WebKit helpers from those of others.

    Args:
        arguments: The program's path and its arguments.
        environment: The whole environment of the program.
        log: The file that gets what the program prints.

    Raises:
        OSError: If the program can't be started.
    """
    system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    attributes, actions, pid = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int()
    argv = [os.fsencode(argument) for argument in arguments]
    system.posix_spawnattr_init(ctypes.byref(attributes))
    system.posix_spawn_file_actions_init(ctypes.byref(actions))
    try:
        flags = ctypes.c_short(_NEW_SESSION | _CLOSE_OTHER_FILES)
        system.posix_spawnattr_setflags(ctypes.byref(attributes), flags)
        system.responsibility_spawnattrs_setdisclaim(ctypes.byref(attributes), 1)
        open_file = system.posix_spawn_file_actions_addopen
        open_file(ctypes.byref(actions), 0, b"/dev/null", os.O_RDONLY, ctypes.c_uint16(0))
        output_flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        for output in (1, 2):
            path = os.fsencode(log)
            open_file(ctypes.byref(actions), output, path, output_flags, ctypes.c_uint16(0o600))
        error = system.posix_spawn(
            ctypes.byref(pid),
            argv[0],
            ctypes.byref(actions),
            ctypes.byref(attributes),
            _to_array(argv),
            _to_array([os.fsencode(f"{name}={value}") for name, value in environment.items()]),
        )
    finally:
        system.posix_spawn_file_actions_destroy(ctypes.byref(actions))
        system.posix_spawnattr_destroy(ctypes.byref(attributes))
    if error:
        raise OSError(error, os.strerror(error), os.fsdecode(argv[0]))
    return Program(pid.value)


def _exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _to_array(texts: Sequence[bytes]) -> ctypes.Array[ctypes.c_char_p]:
    return (ctypes.c_char_p * (len(texts) + 1))(*texts, None)
