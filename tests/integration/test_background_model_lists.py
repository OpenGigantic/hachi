"""Which model a list in ``[routing.capabilities]`` gives to the calls outside a turn."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import LLMNotConfiguredError
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import EXCHANGE, SECRET, ModelServer, configure

Boot = Callable[[], AgentSession]


def _lists(models: list[str], *providers: str) -> str:
    lists = "".join(
        f"{name} = {json.dumps(models)}\n" for name in ("title_generation", "compaction")
    )
    return "\n".join([f"[routing.capabilities]\n{lists}", *providers])


@pytest.mark.parametrize("address", ["http://localhost:PORT", "http://\\u0001"])
def test_a_broken_address_leaves_the_rest_of_the_list(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    caplog: pytest.LogCaptureFixture,
    address: str,
) -> None:
    """BB-591: Hachi didn't start when the first provider of such a list had a broken address."""
    claude = f'[providers.claude]\nkind = "anthropic"\nbase_url = "{address}"\n'
    more = _lists(["claude-haiku-5-5", "small"], f'{claude}api_key_env = "CHOSEN_KEY"\n')
    configure(chosen, "openai-compatible", "own", more=more)

    with caplog.at_level(logging.WARNING):
        boot().chat(f"Please remember this. {SECRET}")

    assert chosen.wait_for("short, specific title")["model"] == "small"
    assert chosen.wait_for("extract_memory_nodes")["model"] == "small"
    assert decoy.requests == []
    [warning, *_] = [r.getMessage() for r in caplog.records if "compaction" in r.getMessage()]
    assert "claude-haiku-5-5" in warning
    assert "allowed_models" not in warning  # That isn't what is wrong.


def test_a_job_uses_the_users_own_model_when_no_address_in_the_list_works(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    """BB-591: the job skipped the facts, as if no model were set up."""
    claude = '[providers.claude]\nkind = "anthropic"\nbase_url = "http://localhost:PORT"\n'
    more = _lists(["claude-haiku-5-5"], f'{claude}api_key_env = "CHOSEN_KEY"\n')
    configure(chosen, "openai-compatible", "own", more=more)

    assert handle_extract_fact(session_id="s1", text=EXCHANGE) == "extracted_typed:1"

    assert chosen.models == {"own"}
    assert decoy.requests == []


@pytest.mark.usefixtures("decoy")
def test_hachi_starts_with_a_broken_address_of_its_own_provider(boot: Boot) -> None:
    """BB-591: it didn't start, so nobody could correct the address in the web UI."""
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        '[provider]\nkind = "anthropic"\nbase_url = "http://localhost:PORT"\n'
        'api_key_env = "CHOSEN_KEY"\n[memory]\nbackend = "fts5_only"\n',
        encoding="utf-8",
    )

    with pytest.raises(LLMNotConfiguredError, match="PORT"):
        boot().chat("Hello")
