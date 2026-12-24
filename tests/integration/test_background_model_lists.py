"""Which model a list in ``[routing.capabilities]`` gives to the calls outside a turn."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import Capability, LLMNotConfiguredError, Message, load_background_client
from hachi.core.resilience import ResilientClient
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


@pytest.mark.parametrize("address", ["nobody listens", "it doesn't have the model"])
def test_the_next_model_of_the_list_takes_over_when_the_first_one_fails(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, address: str
) -> None:
    """BB-597: chats went on to the next model, and titles, summaries, and facts were lost."""
    decoy.missing_models = {"claude-haiku-5-5"}
    url = decoy.url if address != "nobody listens" else "http://127.0.0.1:1"
    claude = f'[providers.claude]\nkind = "anthropic"\nbase_url = "{url}"\n'
    more = _lists(["claude-haiku-5-5", "small"], f'{claude}api_key_env = "CHOSEN_KEY"\n')
    configure(chosen, "openai-compatible", "own", more=more)

    boot().chat("Hello")

    assert chosen.wait_for("short, specific title")["model"] == "small"
    assert handle_extract_fact(session_id="s1", text=EXCHANGE) == "extracted_typed:1"


def test_a_job_closes_the_connections_to_each_model_of_its_list(chosen: ModelServer) -> None:
    more = 'allowed_models = ["small"]\n'
    configure(chosen, "openai-compatible", "own", more=_lists(["own", "small"]))
    settings = get_hachi_paths().global_config_toml
    text = settings.read_text(encoding="utf-8").replace("[memory]", f"{more}[memory]", 1)
    settings.write_text(text, encoding="utf-8")
    client = load_background_client(Capability.COMPACTION)

    assert isinstance(client, ResilientClient)
    client.close()

    with pytest.raises(RuntimeError, match="closed"):
        client.generate([Message(role="user", content="Hello")])
    assert chosen.requests == []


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


@pytest.mark.parametrize("kind", ["openai-compatible", "ollama", "anthropic"])
@pytest.mark.parametrize(
    ("second_kind", "model"),
    [
        ("deepseek", "deepseek-flash"),
        ("groq", "openai/gpt-oss-120b"),
        ("together", "meta-models/Muse-Glimmer-30B"),
        ("gemini", "gemini-2.5-flash"),
        ("groq", "a-model-from-the-users-registry"),
    ],
)
def test_a_background_call_goes_where_a_chat_with_the_same_model_goes(
    decoy: ModelServer,
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    boot: Boot,
    kind: str,
    second_kind: str,
    model: str,
) -> None:
    """BB-592: text for facts and summaries went to the first provider, not to the model's own."""
    second = start_server()
    lists = _lists([model]) + f"reasoning = {json.dumps([model])}\n"
    provider = (
        f'[providers.second]\nkind = "{second_kind}"\nmodel = "another"\n'
        f'base_url = "{second.url}/v1"\napi_key_env = "CHOSEN_KEY"\n'
    )
    configure(chosen, kind, "claude-opus-5-6", more=lists + provider)
    if model == "a-model-from-the-users-registry":
        entry = {"id": model, "provider": second_kind, "capabilities": ["REASONING"]}
        limits = {"context_window": 200_000, "max_output": 8_000}
        registry = get_hachi_paths().config_dir / "model-registry.json"
        registry.write_text(json.dumps([{**entry, **limits}]), encoding="utf-8")

    boot().chat("Hello")
    handle_extract_fact(session_id="s1", text=EXCHANGE)

    facts = [request for request in second.requests if "extract_memory_nodes" in request["body"]]
    assert [name for name, _key in second.chats] == [model]
    assert facts and {request["model"] for request in facts} == {model}
    assert (chosen.requests, decoy.requests) == ([], [])
