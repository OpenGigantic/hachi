"""``hachi run "<task>"`` tells a script whether the task was finished (BB-1354).

Each test runs the real command in its own Hachi home, against a model server on this
machine that sends one prepared answer.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths

Run = Callable[..., Result]

_EVENTS = "text/event-stream"
_TOOL_CALL = {
    "tool_calls": [{"index": 0, "id": "c1", "function": {"name": "list_roles", "arguments": "{}"}}]
}


def _stream(delta: dict[str, object], finish: str = "stop") -> str:
    """Return a streamed reply with one part."""
    usage = {"prompt_tokens": 10, "completion_tokens": 5}
    chunks: list[dict[str, object]] = [
        {"choices": [{"delta": delta, "finish_reason": finish}]},
        {"choices": [], "usage": usage},
    ]
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"


_FIRST_HALF = 'data: {"choices": [{"delta": {"content": "first half"}}]}\n\n'
_ANTHROPIC_FIRST_HALF = "".join(
    f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
    for event in (
        {
            "type": "message_start",
            "message": {
                "id": "m1",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-4-5",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "first half"},
        },
    )
)


class _ModelServer(ThreadingHTTPServer):
    """Sends the same prepared answer to every request, and closes the connection.

    ``missing_bytes`` is how much more the server announces than it sends. None means that
    it announces nothing, so only the end of the stream shows whether the answer is whole.
    """

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.status = 200
        self.content_type = _EVENTS
        self.body = _stream({"content": "the answer"})
        self.missing_bytes: int | None = 0


class _Handler(BaseHTTPRequestHandler):
    server: _ModelServer

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        body = self.server.body.encode()
        self.send_response(self.server.status)
        self.send_header("Content-Type", self.server.content_type)
        if self.server.missing_bytes is not None:
            self.send_header("Content-Length", str(len(body) + self.server.missing_bytes))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


@pytest.fixture
def server() -> Iterator[_ModelServer]:
    model_server = _ModelServer()
    thread = threading.Thread(target=model_server.serve_forever)
    thread.start()
    yield model_server
    model_server.shutdown()
    thread.join()
    model_server.server_close()


@pytest.fixture
def run_task(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch, server: _ModelServer
) -> Run:
    """Return a function that runs one task, with extra lines for ``settings.toml``."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    # A request that misses the server on this machine goes to a proxy that doesn't exist.
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)

    def _run(extra: str = "", kind: str = "openai-compatible", model: str = "gpt-4o") -> Result:
        settings.write_text(
            f'[provider]\nkind = "{kind}"\nmodel = "{model}"\n'
            f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
            'api_key_env = "OPENAI_API_KEY"\n[memory]\nbackend = "in_memory"\n' + extra,
            encoding="utf-8",
        )
        return CliRunner().invoke(app, ["run", "do it"])

    return _run


def test_finished_task_exits_0_and_prints_only_the_reply(run_task: Run) -> None:
    result = run_task()

    assert (result.exit_code, result.stdout) == (0, "the answer\n")


def test_web_page_instead_of_a_reply_exits_1(run_task: Run, server: _ModelServer) -> None:
    """BB-1354: a sign-in page or a wrong address printed a blank line and exited 0."""
    server.content_type = "text/html"
    server.body = "<html><body>Sign in to the network</body></html>"

    result = run_task()

    assert (result.exit_code, result.stdout) == (1, "")
    assert "web page" in result.stderr
    assert "provider.base_url" in result.stderr


@pytest.mark.parametrize(
    ("content_type", "reason"), [("text/html", "web page"), ("application/json", "can't read")]
)
def test_anthropic_address_without_the_api_exits_1(
    run_task: Run,
    server: _ModelServer,
    monkeypatch: pytest.MonkeyPatch,
    content_type: str,
    reason: str,
) -> None:
    """BB-1354: the SDK reported a wrong ``ANTHROPIC_BASE_URL`` as an error without a message."""
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    server.content_type = content_type
    server.body = "{}"

    result = run_task(kind="anthropic", model="claude-haiku-4-5")

    assert (result.exit_code, result.stdout) == (1, "")
    assert reason in result.stderr


@pytest.mark.parametrize(
    "body",
    [_stream({"content": ""}), "data: [DONE]\n\n", ""],
    ids=["no text", "no parts", "no body"],
)
def test_empty_reply_exits_1(run_task: Run, server: _ModelServer, body: str) -> None:
    """BB-1354: a reply without any text printed a blank line and exited 0."""
    server.body = body

    result = run_task()

    assert (result.exit_code, result.stdout) == (1, "")
    assert "empty reply" in result.stderr
    assert "again" in result.stderr


def test_a_declined_task_exits_1_without_half_an_answer(
    run_task: Run, server: _ModelServer
) -> None:
    """BB-650: the half answer was printed, and the command exited 0."""
    server.body = _stream({"content": "First, take a"}, "content_filter")

    result = run_task()

    assert (result.exit_code, result.stdout) == (1, "[DECLINED]\n")
    assert "The model declined to answer. Say it in other words" in result.stderr


def test_a_full_context_window_is_not_carried_on(run_task: Run, server: _ModelServer) -> None:
    """BB-651: the advice was to go on in the conversation, which fills the window again."""
    server.body = _stream({"content": "Half"}, "model_context_window_exceeded")

    result = run_task()

    assert result.exit_code == 3
    assert "context window" in result.stderr
    assert "--continue" not in result.stderr


def test_a_reply_without_room_for_an_answer_exits_3(run_task: Run, server: _ModelServer) -> None:
    """BB-651: it was called an empty reply, and the advice was to run the task again."""
    server.body = _stream({"content": ""}, "length")

    result = run_task()

    assert result.exit_code == 3
    assert "agent.max_tokens" in result.stdout
    assert "output limit" in result.stderr


@pytest.mark.parametrize(
    ("content_type", "prefix"), [(_EVENTS, "data: "), ("application/json", "")]
)
def test_error_sent_as_a_normal_reply_exits_1_with_its_reason(
    run_task: Run, server: _ModelServer, content_type: str, prefix: str
) -> None:
    """BB-1354: some servers answer 200 and put the failure in the body."""
    server.content_type = content_type
    server.body = prefix + json.dumps({"error": {"message": "model gpt-4o is not loaded"}}) + "\n\n"

    result = run_task()

    assert (result.exit_code, result.stdout) == (1, "")
    assert "model gpt-4o is not loaded" in result.stderr


def test_refused_request_exits_1_and_explains_on_stderr(
    run_task: Run, server: _ModelServer
) -> None:
    """BB-1354: the reason went to stdout, where a script reads the reply."""
    server.status = 401
    server.body = "{}"

    result = run_task()

    assert (result.exit_code, result.stdout) == (1, "")
    assert "401" in result.stderr


def test_spending_limit_exits_3(run_task: Run) -> None:
    """BB-1354: a task that a spending limit stopped exited 0."""
    result = run_task("[limits]\nmax_session_cost_usd = 0.0001\n")

    assert result.exit_code == 3
    assert "spending limit" in result.stderr
    assert "settings.toml" in result.stderr


def test_step_limit_exits_3(run_task: Run, server: _ModelServer) -> None:
    """BB-1354: a task that ran out of steps exited 0."""
    server.body = _stream(_TOOL_CALL, "tool_calls")

    result = run_task()

    assert result.exit_code == 3
    assert "step limit" in result.stderr
    assert "hachi run --continue" in result.stderr


@pytest.mark.parametrize("missing_bytes", [100, None], ids=["cut short", "no end mark"])
def test_connection_that_breaks_in_an_answer_exits_1_and_keeps_the_text(
    run_task: Run, server: _ModelServer, missing_bytes: int | None
) -> None:
    """BB-376: the text that had arrived was thrown away, or passed for the whole answer."""
    server.body = _FIRST_HALF
    server.missing_bytes = missing_bytes

    result = run_task()

    assert result.exit_code == 1
    assert result.stdout.startswith("first half")
    assert "incomplete" in result.stdout
    assert "incomplete" in result.stderr
    assert "hachi run --continue" in result.stderr


def test_anthropic_connection_that_breaks_in_an_answer_exits_1_and_keeps_the_text(
    run_task: Run, server: _ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-376: the same, through the Anthropic SDK."""
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    server.body = _ANTHROPIC_FIRST_HALF
    server.missing_bytes = 100

    result = run_task(kind="anthropic", model="claude-haiku-4-5")

    assert result.exit_code == 1
    assert result.stdout.startswith("first half")
    assert "incomplete" in result.stderr


def test_error_in_the_middle_of_an_answer_keeps_the_text_and_the_reason(
    run_task: Run, server: _ModelServer
) -> None:
    """BB-376: only the reason was shown."""
    server.body = _FIRST_HALF + 'data: {"error": {"message": "the model was unloaded"}}\n\n'

    result = run_task()

    assert result.exit_code == 1
    assert result.stdout.startswith("first half")
    assert "the model was unloaded" in result.stdout


def test_reply_cut_off_by_the_token_limit_exits_3_and_keeps_the_text(
    run_task: Run, server: _ModelServer
) -> None:
    """BB-1354: half an answer exited 0."""
    server.body = _stream({"content": "first half"}, "length")

    result = run_task()

    assert result.exit_code == 3
    assert result.stdout.startswith("first half")
    assert "agent.max_tokens" in result.stderr


@pytest.mark.parametrize(
    ("wait_kind", "advice"),
    [
        ("user", "The reply says what. Run hachi run --continue once that is done."),
        ("time", "The reply says how it goes on."),
    ],
)
def test_a_task_that_waits_says_who_carries_it_on(
    run_task: Run, server: _ModelServer, wait_kind: str, advice: str
) -> None:
    """BB-762: it asked for `hachi run --continue`, also when Hachi goes on by itself."""
    at = (datetime.now().astimezone() + timedelta(hours=1)).isoformat()
    wait = {"reason": "Remind me.", "wait_kind": wait_kind, "wait_key": at}
    call = {"name": "core_suspend_workflow", "arguments": json.dumps(wait)}
    server.body = _stream({"tool_calls": [{"index": 0, "id": "c1", "function": call}]})

    result = run_task()

    assert result.exit_code == 3
    assert ("by itself on" in result.stdout) is (wait_kind == "time")
    assert advice in " ".join(result.stderr.split())
