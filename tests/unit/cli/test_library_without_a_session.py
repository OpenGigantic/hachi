"""BB-451: the web library lists the skills before the first conversation starts."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.core.config import get_hachi_paths


@pytest.fixture
def runtime(isolated_hachi_home: Path) -> _InProcessGatewayRuntime:
    get_hachi_paths().skills_dir.mkdir(parents=True, exist_ok=True)
    return _InProcessGatewayRuntime()


def _names(runtime: _InProcessGatewayRuntime) -> set[str]:
    return {skill["name"] for skill in runtime.get_skills()}


def test_the_library_lists_the_bundled_skills(runtime: _InProcessGatewayRuntime) -> None:
    assert "core_weather" in _names(runtime)


def test_a_pack_added_before_the_first_conversation_is_listed(
    runtime: _InProcessGatewayRuntime,
) -> None:
    before = _names(runtime)

    runtime.add_skill_from_kennel("research-agent")

    assert _names(runtime) > before
