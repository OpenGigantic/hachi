"""Background model calls reach only the provider that the user configured (BB-1350).

Each test reads a real ``settings.toml`` and runs model servers on this machine: one for
the configured provider, and decoys that every other key in the environment points to.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import Message, today_utc_str
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession
from hachi.jobs import JobRegistry, JobWorker, SQLiteJobQueue
from tests.integration.model_server import EXCHANGE, OWN_KEY, SECRET, ModelServer, configure


def _memory_text() -> str:
    folder = get_hachi_paths().memory_dir
    return "".join(p.read_text(encoding="utf-8") for p in folder.rglob("*.og"))


# A model's name can look like another provider's, as with the last two.
@pytest.mark.parametrize(
    ("kind", "model"),
    [
        ("openai-compatible", "gpt-4o"),
        ("openrouter", "anthropic/claude-haiku-4.5"),
        ("groq", "llama-3.1-8b-instant"),
        ("together", "meta-llama/Llama-3.3-70B"),
        ("deepseek", "deepseek-chat"),
        ("gemini", "gemini-2.5-flash"),
        ("ollama", "llama3.1:8b"),
        ("ollama", "gpt-oss:20b"),
        ("openai-compatible", "claude-haiku-4-5"),
    ],
)
def test_fact_extraction_goes_only_to_the_configured_provider(
    decoy: ModelServer, chosen: ModelServer, kind: str, model: str
) -> None:
    """BB-1350: the text went to Anthropic whenever ANTHROPIC_API_KEY was set."""
    configure(chosen, kind, model)

    result = handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert decoy.requests == []
    [request] = chosen.requests
    assert SECRET in request["body"]
    assert (request["model"], request["key"], request["tenant"]) == (model, OWN_KEY, "ours")
    assert result == "extracted_typed:1"
    assert SECRET in _memory_text()


def test_fact_extraction_works_without_an_anthropic_key(
    decoy: ModelServer, chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1350: without that key, extraction was skipped for every other provider."""
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    configure(chosen)

    assert handle_extract_fact(session_id="s1", text=EXCHANGE) == "extracted_typed:1"
    assert SECRET in _memory_text()


def test_fact_extraction_on_anthropic_uses_the_users_key(
    decoy: ModelServer, chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1350: extraction always ran on claude-haiku-4-5."""
    configure(chosen, "anthropic", "claude-haiku-5-5")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", OWN_KEY)

    handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert decoy.requests == []
    [request] = chosen.requests
    assert (request["model"], request["key"]) == ("claude-haiku-5-5", OWN_KEY)


def test_fact_extraction_counts_toward_the_daily_spend(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    configure(chosen, "openai-compatible", "gpt-4o")

    handle_extract_fact(session_id="s1", text=EXCHANGE)

    store = SessionStore()
    spent = store.get_daily_spend(today_utc_str())
    store.shutdown()
    assert spent == pytest.approx(0.0125)  # 1,000 tokens each way on gpt-4o


@pytest.mark.parametrize("refuses", [True, False], ids=["refuses-tools", "ignores-tools"])
def test_a_model_without_tool_calls_is_reported(
    decoy: ModelServer, chosen: ModelServer, caplog: pytest.LogCaptureFixture, refuses: bool
) -> None:
    configure(chosen, model="gemma:2b")
    chosen.refuses_tools = refuses
    chosen.supports_tools = False

    with caplog.at_level(logging.WARNING):
        result = handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert result == "skipped:no_tool_call"
    assert decoy.requests == []
    [warning] = [r for r in caplog.records if getattr(r, "activity", None)]
    assert "gemma:2b" in warning.getMessage()
    assert "routing.capabilities" in warning.getMessage()
    assert SECRET not in warning.getMessage()


@pytest.mark.parametrize(
    "routing",
    [
        "",
        '[routing]\ndefault_model = "llama3.1:8b"\n',
        '[routing]\ndefault_model = "llama3.1:8b"\nauto = true\n',
    ],
    ids=["no-routing", "routing", "auto-routing"],
)
def test_a_session_sends_its_background_calls_to_the_configured_provider(
    decoy: ModelServer, chosen: ModelServer, boot: Callable[[], AgentSession], routing: str
) -> None:
    """BB-1350: a turn's title, summary, and facts stay with the provider the user chose."""
    configure(chosen, more=routing)
    session = boot()

    session.chat(f"Please remember this. {SECRET}")
    chosen.wait_for("short, specific title")
    chosen.wait_for("extract_memory_nodes")
    for n in range(240):
        session.memory.add_message(Message(role=("user", "assistant")[n % 2], content=f"m{n}"))
    session.memory.prepare_for_turn()
    chosen.wait_for("Summarize this dropped conversation")

    assert decoy.requests == []
    assert chosen.models == {"llama3.1:8b"}


def test_a_session_on_anthropic_sends_its_background_calls_to_anthropic(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-1350: titles and facts ran on claude-haiku-4-5 whatever the model was."""
    configure(chosen, "anthropic", "claude-haiku-5-5")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)
    session = boot()

    session.chat(f"Please remember this. {SECRET}")
    chosen.wait_for("short, specific title")
    chosen.wait_for("extract_memory_nodes")

    assert decoy.requests == []
    assert chosen.models == {"claude-haiku-5-5"}


def test_a_session_on_anthropic_uses_the_small_model_for_background_calls(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each turn's title and facts would otherwise be billed at the price of Opus."""
    configure(chosen, "anthropic", "claude-opus-5-6")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", OWN_KEY)
    session = boot()

    session.chat(f"Please remember this. {SECRET}")
    title = chosen.wait_for("short, specific title")
    facts = chosen.wait_for("extract_memory_nodes")
    for n in range(240):
        session.memory.add_message(Message(role=("user", "assistant")[n % 2], content=f"m{n}"))
    session.memory.prepare_for_turn()
    summary = chosen.wait_for("Summarize this dropped conversation")

    background = [(request["model"], request["key"]) for request in (title, facts, summary)]
    assert background == [("claude-haiku-5-5", OWN_KEY)] * 3
    assert {model for model, _key in chosen.chats} == {"claude-opus-5-6"}
    assert decoy.requests == []


@pytest.mark.parametrize(
    ("model", "more", "expected"),
    [
        ("claude-opus-5-6", "", "claude-haiku-5-5"),
        (
            "claude-opus-5-6",
            '[routing.capabilities]\ncompaction = ["claude-sonnet-5-6"]\n',
            "claude-sonnet-5-6",
        ),
        # Another vendor's server that speaks Anthropic's protocol has no Claude model.
        ("kimi-k2", "", "kimi-k2"),
    ],
    ids=["small-model", "named-model", "other-vendor"],
)
def test_the_model_that_extracts_facts_on_anthropic(
    decoy: ModelServer,
    chosen: ModelServer,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    more: str,
    expected: str,
) -> None:
    configure(chosen, "anthropic", model, more=more)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)

    handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert decoy.requests == []
    assert chosen.models == {expected}


@pytest.mark.parametrize(
    ("allowed", "expected"),
    [
        ('["claude-opus-5-6"]', "claude-opus-5-6"),
        ('["claude-opus-5-6", "claude-haiku-5-5"]', "claude-haiku-5-5"),
    ],
)
def test_the_small_model_must_be_allowed(
    decoy: ModelServer,
    chosen: ModelServer,
    monkeypatch: pytest.MonkeyPatch,
    allowed: str,
    expected: str,
) -> None:
    """``allowed_models`` limits every call to the provider, so it limits this one too."""
    configure(chosen, "anthropic", "claude-opus-5-6")
    settings = get_hachi_paths().global_config_toml
    text = settings.read_text(encoding="utf-8")
    settings.write_text(
        text.replace("[provider]\n", f"[provider]\nallowed_models = {allowed}\n"), encoding="utf-8"
    )
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)

    handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert chosen.models == {expected}


def test_background_calls_use_the_models_set_for_them(
    decoy: ModelServer, chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    """BB-1350: the settings page saved a model for titles and memory that nothing read."""
    configure(
        chosen,
        more='[routing]\ndefault_model = "llama3.1:8b"\n[routing.capabilities]\n'
        'title_generation = ["tiny-titles"]\ncompaction = ["tiny-memory"]\n',
    )
    session = boot()

    session.chat(f"Please remember this. {SECRET}")

    assert chosen.wait_for("short, specific title")["model"] == "tiny-titles"
    assert chosen.wait_for("extract_memory_nodes")["model"] == "tiny-memory"
    assert decoy.requests == []


def test_an_empty_name_for_background_calls_is_ignored(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    """BB-559: the server was asked for a model that nobody had named."""
    configure(
        chosen,
        "openai-compatible",
        "own-model",
        more='[routing.capabilities]\ncompaction = [""]\n',
    )

    handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert chosen.models == {"own-model"}


def test_a_model_of_another_configured_provider_goes_to_that_provider(
    decoy: ModelServer,
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-1350: the user can send background work to a second provider that they set up."""
    second = start_server()
    monkeypatch.setenv("SECOND_KEY", "key-of-the-second-provider")
    configure(
        chosen,
        more='[routing.capabilities]\ncompaction = ["qwen3"]\n[providers.second]\n'
        f'kind = "openai-compatible"\nmodel = "big"\nallowed_models = ["qwen3"]\n'
        f'base_url = "{second.url}/v1"\napi_key_env = "SECOND_KEY"\n',
    )

    handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert (decoy.requests, chosen.requests) == ([], [])
    [request] = second.requests
    assert (request["model"], request["key"]) == ("qwen3", "key-of-the-second-provider")


def test_a_model_of_a_provider_that_is_not_configured_is_not_used(
    decoy: ModelServer, chosen: ModelServer, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-1350: a key in the environment does not make its provider the user's choice."""
    configure(
        chosen,
        "deepseek",
        "deepseek-chat",
        more='[routing.capabilities]\ncompaction = ["claude-haiku-4-5"]\n',
    )

    with caplog.at_level(logging.WARNING):
        handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert decoy.requests == []
    assert chosen.models == {"deepseek-chat"}
    assert "claude-haiku-4-5" in caplog.text


@pytest.fixture
def queued_job(
    decoy: ModelServer, chosen: ModelServer, boot: Callable[[], AgentSession]
) -> ModelServer:
    """Leave one extraction job in the queue, from a session on *chosen* that has ended."""
    configure(chosen)
    session = boot()
    session.shutdown()  # stops the worker, so the job stays queued
    session.memory.sync_turn(f"Please remember this. {SECRET}", "Noted.")
    return chosen


def _run_queued_job() -> str:
    """Run the queued extraction job here, and return what it reported."""
    outputs: list[str] = []
    registry = JobRegistry()
    registry.register("extract_fact", lambda **job: outputs.append(handle_extract_fact(**job)))
    assert JobWorker(SQLiteJobQueue(), registry=registry).execute_one()
    [output] = outputs
    return output


def test_a_job_that_runs_in_another_process_keeps_its_provider(
    decoy: ModelServer, queued_job: ModelServer
) -> None:
    """BB-1350: a queued job went to whichever provider the next process had a key for."""
    script = (
        "from hachi.core.runtime.job_handlers import handle_extract_fact\n"
        "from hachi.jobs import JobRegistry, JobWorker, SQLiteJobQueue\n"
        "registry = JobRegistry()\n"
        "registry.register('extract_fact', handle_extract_fact)\n"
        "assert JobWorker(SQLiteJobQueue(), registry=registry).execute_one()\n"
    )

    subprocess.run([sys.executable, "-c", script], check=True, timeout=120)

    assert decoy.requests == []
    assert SECRET in queued_job.wait_for("extract_memory_nodes")["body"]
    assert SECRET in _memory_text()


def test_a_job_queued_before_a_provider_change_goes_to_neither_provider(
    decoy: ModelServer,
    queued_job: ModelServer,
    start_server: Callable[[], ModelServer],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BB-1350: text from a chat with one provider must not reach the next one."""
    replacement = start_server()
    configure(replacement, "openai-compatible", "gpt-4o")

    with caplog.at_level(logging.WARNING):
        output = _run_queued_job()

    assert output == "skipped:no_llm_client"
    assert "provider" in caplog.text
    assert [s.requests for s in (decoy, queued_job, replacement)] == [[], [], []]


def test_a_job_queued_after_a_provider_change_goes_to_the_new_provider(
    decoy: ModelServer, chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    """BB-1350: one client was kept for the life of the process."""
    configure(chosen)
    handle_extract_fact(session_id="s1", text=EXCHANGE)
    replacement = start_server()
    configure(replacement, "openai-compatible", "gpt-4o")

    handle_extract_fact(session_id="s2", text=EXCHANGE)

    assert decoy.requests == []
    assert (len(chosen.requests), len(replacement.requests)) == (1, 1)
