"""The gateway asks for more open files than macOS gives a program by default (BB-702)."""

from __future__ import annotations

import sys
from collections.abc import Iterator

import pytest

from hachi.cli.open_files import allow_open_files

if sys.platform == "win32":
    pytest.skip("Windows has no limit on open files", allow_module_level=True)

import resource


@pytest.fixture
def most() -> Iterator[int]:
    """Set the limit to what a program on macOS starts with, and return the highest one."""
    before = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, before[1]))
    yield before[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, before)


def _allowed() -> int:
    return resource.getrlimit(resource.RLIMIT_NOFILE)[0]


def test_a_gateway_may_open_enough_files_for_every_chat(most: int) -> None:
    allow_open_files()

    assert _allowed() == (4096 if most == resource.RLIM_INFINITY else min(4096, most))


def test_a_higher_limit_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resource, "getrlimit", lambda _which: (10_000, resource.RLIM_INFINITY))
    changes: list[object] = []
    monkeypatch.setattr(resource, "setrlimit", lambda *change: changes.append(change))

    allow_open_files()

    assert changes == []
