"""Which model a sub-agent uses (BB-485)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import ToolCall
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer

Boot = Callable[[], AgentSession]


@pytest.mark.parametrize(
    ("model", "allowed", "expected"),
    [
        ("claude-opus-5-6", "", "claude-haiku-5-5"),
        ("claude-opus-5-6", '"claude-opus-5-6", "claude-haiku-5-5"', "claude-haiku-5-5"),
        ("claude-opus-5-6", '"claude-opus-5-6"', "claude-opus-5-6"),
        ("vendor-model-1", "", "vendor-model-1"),
    ],
)
def test_a_sub_agent_uses_a_model_that_the_settings_permit(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, model: str, allowed: str, expected: str
) -> None:
    path = get_hachi_paths().global_config_toml
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'[provider]\nkind = "anthropic"\nmodel = "{model}"\nallowed_models = [{allowed}]\n'
        f'base_url = "{chosen.url}"\napi_key_env = "CHOSEN_KEY"\n'
        '[memory]\nbackend = "fts5_only"\n',
        encoding="utf-8",
    )
    task = {"role": "researcher", "task": "Compare the two offers."}

    answer = boot().loop.registry.execute(ToolCall(id="t1", name="delegate_task", input=task))

    assert "Noted." in str(answer)
    assert chosen.models == {expected}
