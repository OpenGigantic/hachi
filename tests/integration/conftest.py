"""Fixtures for the integration tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration.gateway_restarts import World, run_world


@pytest.fixture
def world(isolated_hachi_home: Path) -> Iterator[World]:
    """A temporary Hachi home whose settings use a fake model."""
    with run_world() as running:
        yield running
