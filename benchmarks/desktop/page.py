"""The server behind the app: a fake model for the gateway, and orders for the page."""

from __future__ import annotations

import contextlib
import json
import queue
import threading
import time
import urllib.parse
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self

_CHUNK_CHARACTERS = 24
_CHUNK_PAUSE_S = 0.003
# WebKit gives up on a request after 60 seconds without an answer.
_ORDER_WAIT_S = 40.0
_PARAGRAPH = "This paragraph has **bold**, `code` and a [link](https://example.com). " * 4
_ANSWER = "\n\n".join(
    [
        "## Heading",
        _PARAGRAPH,
        "```python\nfor i in range(10):\n    print(i)\n```",
        "- one\n- two\n- three",
        _PARAGRAPH,
    ]
)


class PageError(RuntimeError):
    """The page didn't do what it was asked."""


@dataclass(frozen=True, slots=True)
class PageState:
    """What the page said about itself after its last order."""

    page: str
    received_at: float
    visible_s: float
    elements: int


class PageLink:
    """Answers the gateway as its model, and passes orders to the page in the window.

    The page asks for its next order and waits for the answer, so that it does nothing at all
    while the benchmark measures it at rest.
    """

    def __init__(self) -> None:
        self._orders: defaultdict[str, queue.Queue[str]] = defaultdict(queue.Queue)
        self._reports: queue.Queue[tuple[PageState, str]] = queue.Queue()
        self._current_page = ""
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _create_handler(self))
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    @property
    def address(self) -> str:
        """The server's address, for the gateway's settings and the page's driver."""
        return f"http://127.0.0.1:{self._server.server_port}"

    def wait_for_page(self, timeout_s: float) -> PageState:
        """Wait until a page that has just loaded can be used.

        Raises:
            PageError: If none is ready in time.
        """
        state = self._wait_for_report(timeout_s)
        self._current_page = state.page
        return state

    def look(self) -> PageState:
        """Ask the page how it is, and change nothing."""
        return self._order("look", 10)

    def visit(self, paths: Sequence[str]) -> PageState:
        """Open pages of the web UI from its sidebar, one after the other."""
        return self._order("visit", 60, paths=list(paths))

    def chat(self, turns: int) -> PageState:
        """Send messages, each after the answer to the one before."""
        return self._order("chat", 60 + 5 * turns, turns=turns)

    def start_conversation(self) -> PageState:
        """Press the New chat button."""
        return self._order("startConversation", 40)

    def _order(self, action: str, timeout_s: float, **options: int | list[str]) -> PageState:
        self._orders[self._current_page].put(json.dumps({"action": action, **options}))
        state = self._wait_for_report(timeout_s)
        if state.page != self._current_page:
            raise PageError("The page loaded again while it was being measured.")
        return state

    def _wait_for_report(self, timeout_s: float) -> PageState:
        try:
            state, error = self._reports.get(timeout=timeout_s)
        except queue.Empty:
            raise PageError(f"The page didn't answer within {timeout_s:.0f} s.") from None
        if error:
            raise PageError(f"The page reported a problem: {error}")
        return state

    def next_order(self, page: str) -> str | None:
        """Wait for the next order for `page`, and return `None` if there is none for now."""
        try:
            return self._orders[page].get(timeout=_ORDER_WAIT_S)
        except queue.Empty:
            return None

    def receive_report(self, report: dict[str, Any]) -> None:
        """Take what the page says about itself."""
        state = PageState(
            page=report["page"],
            received_at=time.time(),
            visible_s=report["visible_ms"] / 1000,
            elements=report["elements"],
        )
        self._reports.put((state, report["error"]))


def _create_handler(link: PageLink) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            address = urllib.parse.urlparse(self.path)
            if address.path != "/page/next":
                self._answer(200, '{"data": []}')
                return
            order = link.next_order(urllib.parse.parse_qs(address.query)["page"][0])
            self._answer(204 if order is None else 200, order or "")

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/page/report":
                self._answer(200, "")
                link.receive_report(json.loads(body))
            else:
                self._stream_answer()

        def _answer(self, status: int, body: str) -> None:
            # A closed window drops the request with which its page waits for an order.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self._start(status, "application/json")
                self.wfile.write(body.encode())

        def _stream_answer(self) -> None:
            self._start(200, "text/event-stream")
            for start in range(0, len(_ANSWER), _CHUNK_CHARACTERS):
                self._send_event({"content": _ANSWER[start : start + _CHUNK_CHARACTERS]}, None)
                time.sleep(_CHUNK_PAUSE_S)
            self._send_event({}, "stop")
            self.wfile.write(b"data: [DONE]\n\n")

        def _send_event(self, delta: dict[str, str], finish_reason: str | None) -> None:
            choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
            event = {"id": "answer", "object": "chat.completion.chunk", "choices": [choice]}
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()

        def _start(self, status: int, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            # The page comes from the gateway, which is another origin.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            """Keep the terminal for the results."""

    return Handler
