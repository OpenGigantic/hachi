"""The desktop app with the real web UI, whose page runs what a test sends to it."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tests.e2e.web_ui.served import REPO, TOKEN, ServedWebUi

IN_PAGE = Path(__file__).with_name("in_page.js")
PROGRAM = REPO / "desktop/target/debug/hachi-desktop"
_ANSWER_SECONDS = 60

# Asks the test for the next function to run, and sends back what it returned.
_LISTENER = """
(async () => {
  const control = '__CONTROL__';
  const load = Math.random();
  for (;;) {
    const answer = await fetch(`${control}/next?load=${load}`).catch(() => null);
    if (!answer?.ok) return;
    const { id, script, arg } = await answer.json();
    let result;
    try {
      result = { value: (await (0, eval)(`(${script})`)(arg)) ?? null };
    } catch (error) {
      result = { error: String(error) };
    }
    const body = JSON.stringify({ id, ...result });
    await fetch(`${control}/result`, { method: 'POST', body }).catch(() => null);
  }
})();
"""


class PageError(Exception):
    """What a script threw in the page."""


class Control(ThreadingHTTPServer):
    """Passes scripts to the page, and their results to the test."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _ControlHandler)
        self.scripts: queue.Queue[dict[str, Any]] = queue.Queue()
        self.results: queue.Queue[dict[str, Any]] = queue.Queue()
        self.loads: list[str] = []
        self.unanswered: int | None = None
        self._ids = iter(range(1_000_000))
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def evaluate(self, script: str, arg: object = None) -> Any:
        """Run a function in the page and return its result, as Playwright's page does."""
        number = next(self._ids)
        self.scripts.put({"id": number, "script": script, "arg": arg})
        while (result := self.results.get(timeout=_ANSWER_SECONDS))["id"] != number:
            pass  # The late result of a script whose test has gone on.
        if "error" in result:
            raise PageError(f"{result['error']} in {script}")
        return result["value"]


class _ControlHandler(BaseHTTPRequestHandler):
    server: Control

    def do_GET(self) -> None:
        load = self.path.rpartition("=")[2]
        if load not in self.server.loads:
            self.server.loads.append(load)
            # The page before this one can have taken a script, and never answers it now.
            if self.server.unanswered is not None:
                lost = {"id": self.server.unanswered, "error": "The page was replaced"}
                self.server.results.put(lost)
        # A page that was replaced must not take the script from the one after it.
        while load == self.server.loads[-1]:
            try:
                script = self.server.scripts.get(timeout=0.05)
            except queue.Empty:
                continue
            self.server.unanswered = script["id"]
            self._answer(json.dumps(script))
            return
        self.send_error(410)

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.unanswered = None
        self.server.results.put(json.loads(body))
        self._answer("null")

    def _answer(self, body: str) -> None:
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


def make_build(folder: Path, control: Control | None = None) -> Path:
    """Copy the web UI to *folder*, with the scripts of the tests added to its page."""
    shutil.copytree(REPO / "frontend/dist", folder)
    script = IN_PAGE.read_text(encoding="utf-8")
    if control:
        script += _LISTENER.replace("__CONTROL__", f"http://127.0.0.1:{control.server_port}")
    (folder / "in-page.js").write_text(script, encoding="utf-8")
    index = folder / "index.html"
    page = index.read_text(encoding="utf-8")
    assert "</head>" in page
    tag = '<script src="/in-page.js"></script></head>'
    index.write_text(page.replace("</head>", tag), encoding="utf-8")
    return folder


@contextmanager
def run_app(web_ui: ServedWebUi) -> Iterator[subprocess.Popen[bytes]]:
    """Run the app on a gateway that is already there, with the same home."""
    port = web_ui.url.rpartition(":")[2]
    environment = {
        "HOME": str(web_ui.home),
        "CFFIXED_USER_HOME": str(web_ui.home),
        "PATH": os.environ["PATH"],
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "TERM": "dumb",  # With it, the app doesn't ask the login shell.
        "HACHI_DESKTOP_PORT": port,
        "HACHI_DESKTOP_OPENED": str(web_ui.home / "opened"),
        "HACHI_GATEWAY_API_TOKEN": TOKEN,
        "HACHI_SECRET_STORE": "dotenv",
    }
    with (web_ui.home / "app.log").open("wb") as log:
        app = subprocess.Popen([str(PROGRAM)], env=environment, stdout=log, stderr=log)
    try:
        yield app
    finally:
        app.kill()
        app.wait()
