"""The registry knows how many tokens a model accepts."""

from __future__ import annotations

import pytest

from hachi.core.llm import ModelRegistry


@pytest.mark.parametrize(
    ("model", "window"),
    [
        ("claude-haiku-4-5", 200_000),
        ("claude-haiku-4-5-20251001", 200_000),
        ("gpt-4o-mini-2024-07-18", 128_000),
        ("llama3.1", None),
        ("", None),
    ],
)
def test_the_context_window_of_a_model(
    isolated_hachi_home: object, model: str, window: int | None
) -> None:
    registry = ModelRegistry.build(None, None)

    assert registry.context_window_of(model) == window
