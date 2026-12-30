"""An MCP server on this machine that can restart, change its tools, and keep what it receives."""

from __future__ import annotations

import json
import queue
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

CHANGED = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}

# A server that a client starts as a process. It swaps its one tool when that is called, and
# when the file that its first argument names appears.
LOCAL_SERVER = """
import json, pathlib, sys, threading, time
tools = ["old_tool", "new_tool", "newest_tool"]

def swap():
    tools.pop(0)
    changed = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    print(json.dumps(changed), flush=True)

def swap_on_signal(signal):
    while not signal.exists():
        time.sleep(0.02)
    swap()

if len(sys.argv) > 1:
    signal = pathlib.Path(sys.argv[1])
    threading.Thread(target=swap_on_signal, args=(signal,), daemon=True).start()
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    result = {"content": [{"type": "text", "text": "done"}]}
    if request["method"] == "tools/list":
        result = {"tools": [{"name": tools[0], "description": "Does something."}]}
    if request["method"] == "tools/call":
        swap()
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
"""


def tool(name: str, description: str = "Does something.", **more: Any) -> dict[str, Any]:
    """Return a tool as a server describes it."""
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    return {"name": name, "description": description, "inputSchema": schema, **more}


class McpServer(ThreadingHTTPServer):
    """Speaks MCP over streamable HTTP, with a session id, or over a stream of events."""

    def __init__(self, *, has_stream: bool = False) -> None:
        super().__init__(("127.0.0.1", 0), _StreamHandler if has_stream else _McpHandler)
        self.path = "/sse" if has_stream else "/mcp"
        # What each request had as its authorization.
        self.authorizations: list[str | None] = []
        # Where a client with a stream is told to send its requests, if not to this server.
        self.other_address = ""
        # The answers that wait for the stream of each session.
        self.streams: dict[str, queue.Queue[dict[str, Any]]] = {}
        self.tools = [tool("read_item")]
        # The next tool call replaces the tools with these, and says so before it answers.
        self.next_tools: list[dict[str, Any]] | None = None
        # The names of the tools that report a failure.
        self.failing: set[str] = set()
        # The names of the tools whose calls the server refuses with an error of its own.
        self.refusing: set[str] = set()
        # Whether every session is unknown, even one that this server has just started.
        self.forgets_every_session = False
        # Whether a new session is refused.
        self.refuses_sessions = False
        # What happens between the call of a tool and its result.
        self.during_call: Callable[[], None] = lambda: None
        self.received: list[tuple[str, str]] = []
        self._sessions: set[str] = set()
        self._sessions_started = 0
        self._lock = threading.Lock()

    @property
    def url(self) -> str:
        """The address that a person gives to a client."""
        return f"http://127.0.0.1:{self.server_port}{self.path}"

    @property
    def calls_run(self) -> list[str]:
        """The tools that ran, in order."""
        return [name for method, name in self.received if method == "ran"]

    def count(self, method: str) -> int:
        """Return how many requests of this kind arrived."""
        return sum(1 for received, _name in self.received if received == method)

    def restart(self) -> None:
        """Forget every session, as a server does that was stopped and started again."""
        self._sessions.clear()

    def start_session(self) -> str:
        """Start a session, and return its id."""
        with self._lock:
            self._sessions_started += 1
            session = f"session-{self._sessions_started}"
            self._sessions.add(session)
        return session

    def answer(self, request: dict[str, Any], session: str) -> tuple[int, list[dict[str, Any]]]:
        """Return the status and the messages that answer *request*."""
        method, params = request["method"], request.get("params") or {}
        with self._lock:
            self.received.append((method, str(params.get("name", ""))))
            if method == "initialize":
                if self.refuses_sessions:
                    return 503, []
                return 200, [_result(request, {"protocolVersion": "2024-11-05"})]
            if session not in self._sessions or self.forgets_every_session:
                return 404, []
            if "id" not in request:
                return 202, []
            if method == "tools/list":
                return 200, [_result(request, {"tools": self.tools})]
            return 200, self._run_tool(request, params["name"])

    def _run_tool(self, request: dict[str, Any], name: str) -> list[dict[str, Any]]:
        if name in self.refusing:
            error = {"code": -32000, "message": f"{name} says no"}
            return [{"jsonrpc": "2.0", "id": request.get("id"), "error": error}]
        self.received.append(("ran", name))
        content = [{"type": "text", "text": f"{name} says hello"}]
        answer = _result(request, {"content": content, "isError": name in self.failing})
        if self.next_tools is None:
            return [answer]
        self.tools, self.next_tools = self.next_tools, None
        return [CHANGED, answer]


def _result(request: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request.get("id"), "result": result}


class _McpHandler(BaseHTTPRequestHandler):
    server: McpServer

    def do_POST(self) -> None:
        self.server.authorizations.append(self.headers.get("Authorization"))
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if request["method"] == "tools/call":
            self.server.during_call()
        status, messages = self.server.answer(request, self.headers.get("Mcp-Session-Id", ""))
        body = "".join(f"event: message\ndata: {json.dumps(m)}\n\n" for m in messages).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        if request["method"] == "initialize" and status == 200:
            self.send_header("Mcp-Session-Id", self.server.start_session())
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output free of request lines."""


class _StreamHandler(BaseHTTPRequestHandler):
    """Sends every answer as an event on the stream that the client opened first."""

    server: McpServer

    def do_GET(self) -> None:
        self.server.authorizations.append(self.headers.get("Authorization"))
        if self.path != self.server.path:
            self.send_error(404)
            return
        session = self.server.start_session()
        answers = self.server.streams[session] = queue.Queue()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        address = f"{self.server.other_address}/messages?session={session}"
        self.wfile.write(f"event: endpoint\ndata: {address}\n\n".encode())
        while True:
            self.wfile.write(f"event: message\ndata: {json.dumps(answers.get())}\n\n".encode())

    def do_POST(self) -> None:
        self.server.authorizations.append(self.headers.get("Authorization"))
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        session = self.path.rpartition("=")[2]
        _status, messages = self.server.answer(request, session)
        for message in messages:
            self.server.streams[session].put(message)
        self.send_response(202)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output free of request lines."""


@contextmanager
def running_mcp_server(*, has_stream: bool = False) -> Iterator[McpServer]:
    """Run a server until the block ends. With *has_stream*, it answers on a stream of events."""
    server = McpServer(has_stream=has_stream)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
