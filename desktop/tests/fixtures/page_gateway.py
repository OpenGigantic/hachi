"""Stands in for `hachi serve` with a page that tests the window from the inside.

The page runs the script `page.js` in FAKE_FOLDER, and sends back what it finds. The test
reads that from `reports`, and what reached the gateway from `requests`.
"""

import json
import os
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FOLDER = Path(os.environ["FAKE_FOLDER"])
PORT = int(sys.argv[sys.argv.index("--port") + 1])
PAGE = "<!doctype html><title>Hachi</title><body><script src='/page.js'></script>"
PIECES = 3
GROUPS = 10
WRITING = threading.Lock()

# What each script can use. A flag is a file that the test or the page creates.
PRELUDE = """
const until = async (isTrue) => {
  // A request fails when the page starts to go elsewhere, also if the app then refuses that.
  const tryOnce = async () => isTrue();
  while (!(await tryOnce().catch(() => false))) await new Promise((done) => setTimeout(done, 20));
};
const send = (path, body) => fetch(path, { method: 'POST', body }).then((answer) => answer.ok);
const report = (name, value = null) =>
  until(() => send('/report', JSON.stringify({ name, value })));
const set = (flag) => until(() => send(`/flag/${flag}`));
const isSet = async (flag) => (await fetch(`/flag/${flag}`)).json();
const read = async (file) => (await fetch(`/file/${file}`)).text();
const accepts = async (token) =>
  (await fetch('/capabilities', { headers: { Authorization: `Bearer ${token}` } })).ok;
"""


class Gateway(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self._note()
        address = urlsplit(self.path)
        if address.path == "/health":
            self._answer(json.dumps({"service": "hachi-gateway"}))
        elif address.path in {"/capabilities", "/integrations"}:
            self._answer_if_signed_in(address.path)
        elif address.path.startswith("/flag/"):
            self._answer(json.dumps((FOLDER / address.path[6:]).exists()))
        elif address.path.startswith("/file/"):
            file = FOLDER / address.path[6:]
            self._answer(file.read_text() if file.exists() else "", "text/plain")
        elif address.path == "/pieces":
            self._send_pieces()
        elif address.path == "/together":
            self._send_together()
        elif address.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", parse_qs(address.query)["to"][0])
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif address.path == "/page.js":
            script = (FOLDER / "page.js").read_text()
            failed = ".catch((error) => report('error', `${error}\\n${error?.stack}`))"
            self._answer(f"{PRELUDE}(async () => {{{script}\n}})(){failed};", "text/javascript")
        elif os.environ.get("FAKE_API_ONLY"):
            self._answer("{}")
        else:
            self._answer(PAGE, "text/html; charset=utf-8")

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"] or 0)).decode()
        self._note()
        if self.path == "/report" and body:  # A page that goes elsewhere can leave it out.
            append("reports", body)
        elif self.path.startswith("/flag/"):
            (FOLDER / self.path[6:]).touch()
        self._answer("null")

    def _answer_if_signed_in(self, path: str) -> None:
        expected = f"Bearer {(FOLDER / 'token').read_text()}"
        if self.headers["Authorization"] != expected:
            self._answer('{"code": "unauthorized"}', status=401)
            return
        (FOLDER / f"read-{path[1:]}").write_text(self.headers["Authorization"][7:])
        accounts = FOLDER / "integrations"
        is_list = path == "/integrations" and accounts.exists()
        self._answer(accounts.read_text() if is_list else "[]")

    def _send_pieces(self) -> None:
        """Send each piece only after the page has said that it got the one before."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for number in range(PIECES):
            self.wfile.write(f"data: {number}\n\n".encode())
            self.wfile.flush()
            while not (FOLDER / f"got-{number}").exists():
                threading.Event().wait(0.01)

    def _send_together(self) -> None:
        """Send events in groups, as uvicorn does with several of the same moment.

        The next group follows only after the page has said that it got the whole one before.
        """
        head = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked"
        self.wfile.write(f"{head}\r\n\r\n".encode())
        self.wfile.flush()
        for group in range(GROUPS):
            pieces = [f"data: {group}.{number}\n\n" for number in range(PIECES)]
            self.wfile.write("".join(f"{len(p):x}\r\n{p}\r\n" for p in pieces).encode())
            self.wfile.flush()
            while not (FOLDER / f"got-group-{group}").exists():
                threading.Event().wait(0.01)
        self.wfile.write(b"0\r\n\r\n")
        self.close_connection = True

    def _answer(self, body: str, content_type: str = "application/json", status: int = 200) -> None:
        content = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _note(self) -> None:
        is_page = "Mozilla" in (self.headers["User-Agent"] or "")
        request = {"method": self.command, "path": self.path, "from_page": is_page}
        append("requests", json.dumps(request))

    def log_message(self, format: str, *args: object) -> None:
        """Keep the output for what the tests look for."""


class Starting(BaseHTTPRequestHandler):
    """A gateway that takes long to start: it drops each request, and notes one for a page."""

    def do_GET(self) -> None:
        if "Mozilla" in (self.headers["User-Agent"] or ""):
            (FOLDER / "asked-too-early").touch()
        self.close_connection = True

    def log_message(self, format: str, *args: object) -> None:
        """Keep the output for what the tests look for."""


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        """A page that goes away drops its connections, which is no failure."""


def append(name: str, line: str) -> None:
    with WRITING, (FOLDER / name).open("a") as file:
        file.write(f"{line}\n")


def save_and_leave(_number: int, _frame: object) -> None:
    (FOLDER / "saved").touch()
    os._exit(0)


append("starts", str(os.getpid()))
if (failure := FOLDER / "failure").exists():
    sys.exit(int(failure.read_text()))
signal.signal(signal.SIGTERM, save_and_leave)
if (FOLDER / "hold").exists():
    with Server(("127.0.0.1", PORT), Starting) as starting:
        threading.Thread(target=starting.serve_forever).start()
        while (FOLDER / "hold").exists():
            threading.Event().wait(0.01)
        starting.shutdown()
Server(("127.0.0.1", PORT), Gateway).serve_forever()
