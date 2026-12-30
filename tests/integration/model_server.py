"""Model servers on this machine that stand in for real providers, and keep what they receive."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from hachi.core.config import get_hachi_paths

SECRET = "The billing service deploys on Thursdays."
EXCHANGE = f"User: remember this. {SECRET} Assistant: Noted."
OWN_KEY = "key-of-the-chosen-provider"
NODES = {"nodes": [{"name": "deploy-day", "role": "fact", "dense": SECRET}]}
DECLINED = {"type": "refusal", "category": "cyber", "explanation": "It could enable harm."}
# What a filter in front of the model says when it stops a request.
FILTERED = {"message": "The prompt was filtered.", "code": "content_filter", "param": "prompt"}
NO_TOOLS = "registry.ollama.ai/library/gemma:2b does not support tools"
NO_PICTURES = "body.messages.2.user.content : Input should be a valid string"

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


Raw = tuple[int, dict[str, str], str | list[bytes]]


class ModelServer(ThreadingHTTPServer):
    """Speaks both model protocols, and keeps each request that reaches it."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), ModelHandler)
        self.requests: list[dict[str, Any]] = []
        self.supports_tools = True
        self.refuses_tools = False
        # A text whose requests it refuses, as a provider does with a picture.
        self.refuses = ""
        # How many of them a request may have, and how it answers one with more.
        self.takes = 0
        self.refusal = (400, json.dumps({"error": {"message": NO_PICTURES}}))
        self.fails_extraction = False
        self.missing_models: set[str] = set()
        # A text whose requests get only the first half of an answer.
        self.cuts_off = ""
        # A text that the model declines, for as long as a request contains it.
        self.declines = ""
        # Whether a filter in front of the model stops such a request, as on Azure.
        self.has_filter = False
        # Why its answers end, as Claude says it.
        self.stop_reason = "end_turn"
        self.answer = "Noted."
        # The status, headers, and body that it sends instead of any answer. The parts of a
        # body in several parts arrive one by one.
        self.raw: Raw | None = None
        # Returns the same for one request, or None to answer it as usual.
        self.scripted: Callable[[dict[str, Any]], Raw | None] = lambda request: None
        # What it answers to a GET, by path. Then there is nothing at any other path.
        self.pages: dict[str, Any] = {}
        self.title = "A short text"
        self.facts = NODES
        # The tool calls it makes, one in each of its next replies to a chat.
        self.calls: list[dict[str, Any]] = []
        # What happens while it reads a message for facts.
        self.before_facts: Callable[[], None] = lambda: None
        # What happens between the first part of an answer and the rest.
        self.during_answer: Callable[[], None] = lambda: None
        self._arrived = threading.Condition()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def models(self) -> set[str]:
        return {request["model"] for request in self.requests}

    @property
    def chats(self) -> list[tuple[str, str]]:
        """The model and key of each chat call, which are the calls that stream."""
        return [(r["model"], r["key"]) for r in self.requests if r["stream"]]

    @property
    def last_chat(self) -> dict[str, Any]:
        """The newest request of a chat. A call in the background can arrive after it."""
        return [request for request in self.requests if request["stream"]][-1]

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


class ModelHandler(BaseHTTPRequestHandler):
    server: ModelServer

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        request = json.loads(body)
        if self.path in {"/api/generate", "/api/show"}:  # Questions about the model itself.
            self._send(200, "{}")
            return
        extracts = "extract_memory_nodes" in body
        key = self.headers.get("x-api-key") or self.headers.get("Authorization", "")
        kept = {
            "model": request["model"],
            "key": key.removeprefix("Bearer "),
            "tenant": self.headers.get("X-Tenant"),
            "stream": bool(request.get("stream")),
            "body": body,
        }
        self.server.keep(kept)
        if raw := self.server.raw or self.server.scripted(kept):
            self._send_raw(*raw)
        elif self.server.cuts_off and self.server.cuts_off in body:
            answer = self._openai_reply(request, extracts).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer[: len(answer) // 2])
        elif extracts and self.server.fails_extraction:
            self._send(500, json.dumps({"error": {"message": "The server is overloaded."}}))
        elif request["model"] in self.server.missing_models:
            self._send(404, json.dumps({"error": {"message": "There is no such model."}}))
        elif extracts and self.server.refuses_tools:
            self._send(400, json.dumps({"error": {"message": NO_TOOLS}}))
        elif self.server.refuses and body.count(self.server.refuses) > self.server.takes:
            self._send(*self.server.refusal)
        elif self.server.has_filter and self._declines(request):
            self._send(400, json.dumps({"error": FILTERED}))
        elif self.path.endswith("/messages"):
            self._send(200, self._anthropic_reply(request, extracts))
        else:
            self._send(200, self._openai_reply(request, extracts and self.server.supports_tools))

    def do_GET(self) -> None:
        """Keep a request for the list of models, and answer with an empty one.

        Ollama's list of the models in memory is empty too, as if it had none loaded.
        """
        if self.path == "/api/ps":
            self._send(200, json.dumps({"models": []}))
            return
        key = self.headers.get("x-api-key") or self.headers.get("Authorization", "")
        self.server.keep(
            {
                "model": "",
                "key": key.removeprefix("Bearer "),
                "tenant": self.headers.get("X-Tenant"),
                "stream": False,
                "body": self.path,
            }
        )
        if self.server.raw:
            self._send_raw(*self.server.raw)
        elif self.server.pages:
            page = self.server.pages.get(urlsplit(self.path).path)
            self._send(404 if page is None else 200, json.dumps(page))
        else:
            self._send(200, json.dumps({"data": []}))

    def do_CONNECT(self) -> None:
        """Keep a call to a real provider, which this server receives as its proxy."""
        self.server.keep({"model": "", "key": "", "stream": False, "body": self.path})
        self.send_error(502)

    def _openai_reply(self, request: dict[str, Any], extracts: bool) -> str:
        usage = {"prompt_tokens": 1_000, "completion_tokens": 1_000}
        if request.get("stream"):
            delta: dict[str, Any] = {"content": self._answer(request)}
            if self.server.calls:
                call = self.server.calls.pop(0)
                function = {"name": call["name"], "arguments": json.dumps(call["input"])}
                delta = {"tool_calls": [{"index": 0, "id": "call-1", "function": function}]}
            chunks = [
                {"choices": [{"delta": delta, "finish_reason": self._finish_reason(request)}]},
                {"choices": [], "usage": usage},
            ]
            return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        message: dict[str, Any] = {"content": self.server.title}
        if extracts:
            self.server.before_facts()
            call = {"name": "extract_memory_nodes", "arguments": json.dumps(self.server.facts)}
            message = {"tool_calls": [{"id": "c1", "function": call}]}
        return json.dumps({"choices": [{"message": message}], "usage": usage})

    def _anthropic_reply(self, request: dict[str, Any], extracts: bool) -> str:
        return _anthropic_reply(
            request, extracts, self._answer(request), self._stop_reason(request)
        )

    def _answer(self, request: dict[str, Any]) -> str:
        """Return the answer, or the few words that came before the model declined."""
        return "First," if self._stop_reason(request) == "refusal" else self.server.answer

    def _declines(self, request: dict[str, Any]) -> bool:
        return bool(self.server.declines) and self.server.declines in json.dumps(request)

    def _stop_reason(self, request: dict[str, Any]) -> str:
        return "refusal" if self._declines(request) else self.server.stop_reason

    def _finish_reason(self, request: dict[str, Any]) -> str:
        as_openai = {"refusal": "content_filter", "max_tokens": "length"}
        return as_openai.get(self._stop_reason(request), "stop")

    def _send_raw(self, status: int, headers: dict[str, str], body: str | list[bytes]) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        for part in [body.encode()] if isinstance(body, str) else body:
            self.wfile.write(part)
            self.wfile.flush()
            time.sleep(0.02)

    def _send(self, status: int, text: str) -> None:
        stream = text.startswith(("event:", "data:"))
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        first, separator, rest = text.partition("\n\n") if stream else (text, "", "")
        self.wfile.write((first + separator).encode())
        if rest:
            self.wfile.flush()
            self.server.during_answer()
            self.wfile.write(rest.encode())

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the server quiet."""


def _anthropic_reply(request: dict[str, Any], extracts: bool, answer: str, stop_reason: str) -> str:
    text = {"type": "text", "text": answer}
    call = {"type": "tool_use", "id": "c1", "name": "extract_memory_nodes", "input": NODES}
    message = {
        "id": "m1",
        "type": "message",
        "role": "assistant",
        "model": request["model"],
        "content": [call if extracts else text],
        "stop_reason": stop_reason,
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
            "delta": {
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "stop_details": DECLINED if stop_reason == "refusal" else None,
            },
            "usage": {"output_tokens": 1_000},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def configure(
    server: ModelServer, kind: str = "ollama", model: str = "llama3.1:8b", more: str = ""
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
