"""Find the processes that belong to an app, and read what each one costs.

WebKit runs a page, its drawing, and its network access in processes that launchd starts, so
they aren't children of the app. macOS records the app as the process responsible for them,
and so does this module. That only works for an app started with `launch.spawn`, because one
started from a shell is the terminal's responsibility, as are the helpers it starts.
"""

from __future__ import annotations

import ctypes
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import cache

MEGABYTE = 1024 * 1024
_RUSAGE_INFO_V4 = 4


class Role(StrEnum):
    """What a process does for the app."""

    APP = "app"
    CONTENT = "content"
    GPU = "gpu"
    NETWORK = "network"
    OTHER = "other"
    GATEWAY = "gateway"


@dataclass(frozen=True, slots=True)
class Process:
    """A running process. macOS holds `responsible` to account for what it does."""

    pid: int
    parent: int
    responsible: int
    command: str


@dataclass(frozen=True, slots=True)
class Usage:
    """What a process costs now, and what it has used since it started."""

    footprint_mb: float
    cpu_seconds: float
    wakeups: int


# WebKit names its helpers after what they do, and Chrome says it in an argument.
_ROLE_MARKS = (
    ("com.apple.WebKit.WebContent", Role.CONTENT),
    ("com.apple.WebKit.GPU", Role.GPU),
    ("com.apple.WebKit.Networking", Role.NETWORK),
    ("--type=renderer", Role.CONTENT),
    ("--type=gpu-process", Role.GPU),
    ("--utility-sub-type=network.mojom.NetworkService", Role.NETWORK),
)


def attribute(processes: Iterable[Process], app: int, gateway: int) -> dict[int, Role]:
    """Say which processes belong to the app and its gateway, and what each one does.

    Args:
        processes: Every process on the computer.
        app: The app's process id. It has to be its own responsible process.
        gateway: The gateway's process id. What it starts counts as the gateway too.

    Returns:
        The role of each process that belongs to either, by process id.
    """
    known = {process.pid: process for process in processes}
    roles = {}
    for process in known.values():
        if _descends_from(process, gateway, known):
            roles[process.pid] = Role.GATEWAY
        elif process.pid == app:
            roles[process.pid] = Role.APP
        elif process.responsible == app or _descends_from(process, app, known):
            marks = (role for mark, role in _ROLE_MARKS if mark in process.command)
            roles[process.pid] = next(marks, Role.OTHER)
    return roles


def _descends_from(process: Process, ancestor: int, known: Mapping[int, Process]) -> bool:
    current: Process | None = process
    while current is not None and current.pid != ancestor:
        current = known.get(current.parent)
    return current is not None


def list_processes() -> list[Process]:
    """Return every running process."""
    listing = subprocess.run(
        ["/bin/ps", "-axwwo", "pid=,ppid=,command="], capture_output=True, text=True, check=True
    )
    rows = (line.split(None, 2) for line in listing.stdout.splitlines())
    return [
        Process(int(row[0]), int(row[1]), responsible_for(int(row[0])), row[2])
        for row in rows
        if len(row) == 3
    ]


def responsible_for(pid: int) -> int:
    """Return the process that macOS holds responsible for `pid`, or -1 if `pid` has ended."""
    return int(_system().responsibility_get_pid_responsible_for_pid(ctypes.c_int(pid)))


def read_usage(pid: int) -> Usage | None:
    """Return what a process costs, or `None` if it has ended.

    The footprint is the figure that Activity Monitor shows. It counts memory that is compressed
    or shared with the GPU, and leaves out what other processes share, unlike the resident size.
    """
    usage = _RusageInfo()
    if _system().proc_pid_rusage(ctypes.c_int(pid), _RUSAGE_INFO_V4, ctypes.byref(usage)) != 0:
        return None
    return Usage(
        footprint_mb=usage.phys_footprint / MEGABYTE,
        cpu_seconds=(usage.user_time + usage.system_time) * _seconds_per_tick(),
        wakeups=usage.interrupt_wkups,
    )


class _RusageInfo(ctypes.Structure):
    """`struct rusage_info_v4` of `sys/resource.h`, with the names of the fields read here."""

    _fields_ = (
        ("uuid", ctypes.c_uint8 * 16),
        ("user_time", ctypes.c_uint64),
        ("system_time", ctypes.c_uint64),
        ("pkg_idle_wkups", ctypes.c_uint64),
        ("interrupt_wkups", ctypes.c_uint64),
        ("pageins_wired_resident", ctypes.c_uint64 * 3),
        ("phys_footprint", ctypes.c_uint64),
        ("rest", ctypes.c_uint64 * 27),
    )


class _Timebase(ctypes.Structure):
    _fields_ = (("numerator", ctypes.c_uint32), ("denominator", ctypes.c_uint32))


@cache
def _system() -> ctypes.CDLL:
    return ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)


@cache
def _seconds_per_tick() -> float:
    timebase = _Timebase()
    _system().mach_timebase_info(ctypes.byref(timebase))
    return float(timebase.numerator / timebase.denominator / 1e9)
