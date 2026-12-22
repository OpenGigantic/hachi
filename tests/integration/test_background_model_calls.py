"""Background model calls reach only the provider that the user configured (BB-350).

Each test reads a real ``settings.toml`` and runs model servers on this machine: one for
the configured provider, and decoys that every other key in the environment points to.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.llm import Message, today_utc_str
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.jobs import JobRegistry, JobWorker, SQLiteJobQueue

SECRET = "The billing service deploys on Thursdays."
EXCHANGE = f"User: remember this. {SECRET} Assistant: Noted."
OWN_KEY = "key-of-the-chosen-provider"
NODES = {"nodes": [{"name": "deploy-day", "role": "fact", "dense": SECRET}]}
NO_TOOLS = "registry.ollama.ai/library/gemma:2b does not support tools"

# Every variable that could point a model call at another provider.
DECOY_KEYS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "GROQ_API_KEY",
    "TOGETHER_API_KEY",
    "DEEPSEEK_API_KEY",
    "GEMINI_API_KEY",
)


class _ModelServer(ThreadingHTTPServer):
    """Speaks both model protocols, and keeps each request that reaches it."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _ModelHandler)
        self.requests: list[dict[str, Any]] = []
        self.supports_tools = True
        self.refuses_tools = False
        self._arrived = threading.Condition()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def models(self) -> set[str]:
        return {request["model"] for request in self.requests}

    def keep(self, request: dict[str, Any]) -> None:
        with self._arrived:
            self.requests.append(request)
            self._arrived.notify_all()

    def wait_for(self, text: str) -> dict[str, Any]:
        """Return the first request whose body contains *text*, once it arrives."""

        def _find() -> dict[str, Any] | None:
            return next((r for r in self.requests if text in r["body"]), None)

        with self._arrived:
            found = self._arrived.wait_for(_find, timeout=30)
        assert found, f"no request with {text!r} arrived"
        return found


class _ModelHandler(BaseHTTPRequestHandler):
    server: _ModelServer

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        request = json.loads(body)
        extracts = "extract_memory_nodes" in body
        key = self.headers.get("x-api-key") or self.headers.get("Authorization", "")
        self.server.keep(
            {
                "model": request["model"],
                "key": key.removeprefix("Bearer "),
                "tenant": self.headers.get("X-Tenant"),
                "body": body,
            }
        )
        if extracts and self.server.refuses_tools:
            self._send(400, json.dumps({"error": {"message": NO_TOOLS}}))
        elif self.path.endswith("/messages"):
            self._send(200, _anthropic_reply(request, extracts))
        else:
            self._send(200, _openai_reply(request, extracts and self.server.supports_tools))

    def _send(self, status: int, text: str) -> None:
        stream = text.startswith(("event:", "data:"))
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the server quiet."""


def _openai_reply(request: dict[str, Any], extracts: bool) -> str:
    usage = {"prompt_tokens": 1_000, "completion_tokens": 1_000}
    if request.get("stream"):
        chunks = [
            {"choices": [{"delta": {"content": "Noted."}, "finish_reason": "stop"}]},
            {"choices": [], "usage": usage},
        ]
        return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    message: dict[str, Any] = {"content": "A short text"}
    if extracts:
        call = {"name": "extract_memory_nodes", "arguments": json.dumps(NODES)}
        message = {"tool_calls": [{"id": "c1", "function": call}]}
    return json.dumps({"choices": [{"message": message}], "usage": usage})


def _anthropic_reply(request: dict[str, Any], extracts: bool) -> str:
    text = {"type": "text", "text": "Noted."}
    call = {"type": "tool_use", "id": "c1", "name": "extract_memory_nodes", "input": NODES}
    message = {
        "id": "m1",
        "type": "message",
        "role": "assistant",
        "model": request["model"],
        "content": [call if extracts else text],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1_000, "output_tokens": 1_000},
    }
    if not request.get("stream"):
        return json.dumps(message)
    events: list[dict[str, Any]] = [
        {"type": "message_start", "message": {**message, "content": []}},
        {"type": "content_block_start", "index": 0, "content_block": {**text, "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {**text, "type": "text_delta"}},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 1_000},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


@pytest.fixture
def start_server() -> Iterator[Callable[[], _ModelServer]]:
    """Return a function that starts a model server, which stops when the test ends."""
    running: list[tuple[_ModelServer, threading.Thread]] = []

    def _start() -> _ModelServer:
        server = _ModelServer()
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        running.append((server, thread))
        return server

    yield _start
    for server, thread in running:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def chosen(start_server: Callable[[], _ModelServer]) -> _ModelServer:
    """The server of the provider in ``settings.toml``."""
    return start_server()


@pytest.fixture
def decoy(
    isolated_hachi_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    start_server: Callable[[], _ModelServer],
) -> _ModelServer:
    """The server that every provider variable in the environment points to."""
    server = start_server()
    for name in DECOY_KEYS:
        monkeypatch.setenv(name, "key-of-another-provider")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", server.url)
    monkeypatch.setenv("OPENAI_BASE_URL", f"{server.url}/v1")
    monkeypatch.setenv("OLLAMA_HOST", f"{server.url}/v1")
    monkeypatch.setenv("CHOSEN_KEY", OWN_KEY)
    return server


def _configure(
    server: _ModelServer, kind: str = "ollama", model: str = "llama3.1:8b", more: str = ""
) -> None:
    """Save a provider that *server* stands in for as the user's choice."""
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        f'[provider]\nkind = "{kind}"\nmodel = "{model}"\n'
        f'base_url = "{server.url}/v1"\napi_key_env = "CHOSEN_KEY"\n'
        f'headers = {{ "X-Tenant" = "ours" }}\n'
        f'[memory]\nbackend = "fts5_only"\n{more}',
        encoding="utf-8",
    )


def _memory_text() -> str:
    folder = get_hachi_paths().memory_dir
    return "".join(p.read_text(encoding="utf-8") for p in folder.rglob("*.og"))


@pytest.fixture
def boot() -> Iterator[Callable[[], AgentSession]]:
    """Return a function that boots a session, which shuts down when the test ends."""
    sessions: list[AgentSession] = []

    def _boot() -> AgentSession:
        sessions.append(boot_agent())
        return sessions[-1]

    yield _boot
    for session in sessions:
        session.shutdown()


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
    decoy: _ModelServer, chosen: _ModelServer, kind: str, model: str
) -> None:
    """BB-350: the text went to Anthropic whenever ANTHROPIC_API_KEY was set."""
    _configure(chosen, kind, model)

    result = handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert decoy.requests == []
    [request] = chosen.requests
    assert SECRET in request["body"]
    assert (request["model"], request["key"], request["tenant"]) == (model, OWN_KEY, "ours")
    assert result == "extracted_typed:1"
    assert SECRET in _memory_text()


def test_fact_extraction_works_without_an_anthropic_key(
    decoy: _ModelServer, chosen: _ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-350: without that key, extraction was skipped for every other provider."""
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    _configure(chosen)

    assert handle_extract_fact(session_id="s1", text=EXCHANGE) == "extracted_typed:1"
    assert SECRET in _memory_text()


def test_fact_extraction_on_anthropic_uses_the_users_model(
    decoy: _ModelServer, chosen: _ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-350: extraction always ran on claude-haiku-4-5."""
    _configure(chosen, "anthropic", "claude-haiku-5-5")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", OWN_KEY)

    handle_extract_fact(session_id="s1", text=EXCHANGE)

    assert decoy.requests == []
    [request] = chosen.requests
    assert (request["model"], request["key"]) == ("claude-haiku-5-5", OWN_KEY)


def test_fact_extraction_counts_toward_the_daily_spend(
    decoy: _ModelServer, chosen: _ModelServer
) -> None:
    _configure(chosen, "openai-compatible", "gpt-4o")

    handle_extract_fact(session_id="s1", text=EXCHANGE)

    store = SessionStore()
    spent = store.get_daily_spend(today_utc_str())
    store.shutdown()
    assert spent == pytest.approx(0.0125)  # 1,000 tokens each way on gpt-4o


@pytest.mark.parametrize("refuses", [True, False], ids=["refuses-tools", "ignores-tools"])
def test_a_model_without_tool_calls_is_reported(
    decoy: _ModelServer, chosen: _ModelServer, caplog: pytest.LogCaptureFixture, refuses: bool
) -> None:
    _configure(chosen, model="gemma:2b")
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
    decoy: _ModelServer, chosen: _ModelServer, boot: Callable[[], AgentSession], routing: str
) -> None:
    """BB-350: a turn's title, summary, and facts stay with the provider the user chose."""
    _configure(chosen, more=routing)
    session = boot()

    session.chat(f"Please remember this. {SECRET}")
    chosen.wait_for("short, specific title")
    chosen.wait_for("extract_memory_nodes")
    for n in range(40):
        session.memory.add_message(Message(role=("user", "assistant")[n % 2], content=f"m{n}"))
    session.memory.prepare_for_turn()
    chosen.wait_for("Summarize this dropped conversation")

    assert decoy.requests == []
    assert chosen.models == {"llama3.1:8b"}


def test_a_session_on_anthropic_never_uses_a_model_the_user_did_not_pick(
    decoy: _ModelServer,
    chosen: _ModelServer,
    boot: Callable[[], AgentSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-350: titles and facts ran on claude-haiku-4-5 whatever the model was."""
    _configure(chosen, "anthropic", "claude-haiku-5-5")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", chosen.url)
    session = boot()

    session.chat(f"Please remember this. {SECRET}")
    chosen.wait_for("short, specific title")
    chosen.wait_for("extract_memory_nodes")

    assert decoy.requests == []
    assert chosen.models == {"claude-haiku-5-5"}


def test_background_calls_use_the_models_set_for_them(
    decoy: _ModelServer, chosen: _ModelServer, boot: Callable[[], AgentSession]
) -> None:
    """BB-350: the settings page saved a model for titles and memory that nothing read."""
    _configure(
        chosen,
        more='[routing]\ndefault_model = "llama3.1:8b"\n[routing.capabilities]\n'
        'title_generation = ["tiny-titles"]\ncompaction = ["tiny-memory"]\n',
    )
    session = boot()

    session.chat(f"Please remember this. {SECRET}")

    assert chosen.wait_for("short, specific title")["model"] == "tiny-titles"
    assert chosen.wait_for("extract_memory_nodes")["model"] == "tiny-memory"
    assert decoy.requests == []


def test_a_model_of_another_configured_provider_goes_to_that_provider(
    decoy: _ModelServer,
    chosen: _ModelServer,
    start_server: Callable[[], _ModelServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-350: the user can send background work to a second provider that they set up."""
    second = start_server()
    monkeypatch.setenv("SECOND_KEY", "key-of-the-second-provider")
    _configure(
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
    decoy: _ModelServer, chosen: _ModelServer, caplog: pytest.LogCaptureFixture
) -> None:
    """BB-350: a key in the environment does not make its provider the user's choice."""
    _configure(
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
    decoy: _ModelServer, chosen: _ModelServer, boot: Callable[[], AgentSession]
) -> _ModelServer:
    """Leave one extraction job in the queue, from a session on *chosen* that has ended."""
    _configure(chosen)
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
    decoy: _ModelServer, queued_job: _ModelServer
) -> None:
    """BB-350: a queued job went to whichever provider the next process had a key for."""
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
    decoy: _ModelServer,
    queued_job: _ModelServer,
    start_server: Callable[[], _ModelServer],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BB-350: text from a chat with one provider must not reach the next one."""
    replacement = start_server()
    _configure(replacement, "openai-compatible", "gpt-4o")

    with caplog.at_level(logging.WARNING):
        output = _run_queued_job()

    assert output == "skipped:no_llm_client"
    assert "provider" in caplog.text
    assert [s.requests for s in (decoy, queued_job, replacement)] == [[], [], []]


def test_a_job_queued_after_a_provider_change_goes_to_the_new_provider(
    decoy: _ModelServer, chosen: _ModelServer, start_server: Callable[[], _ModelServer]
) -> None:
    """BB-350: one client was kept for the life of the process."""
    _configure(chosen)
    handle_extract_fact(session_id="s1", text=EXCHANGE)
    replacement = start_server()
    _configure(replacement, "openai-compatible", "gpt-4o")

    handle_extract_fact(session_id="s2", text=EXCHANGE)

    assert decoy.requests == []
    assert (len(chosen.requests), len(replacement.requests)) == (1, 1)
