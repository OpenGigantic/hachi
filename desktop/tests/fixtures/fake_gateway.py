"""Stands in for `hachi serve`: answers the routes that the app asks before it shows the UI."""

import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FOLDER = Path(os.environ["FAKE_FOLDER"])
PORT = int(sys.argv[sys.argv.index("--port") + 1])


class Gateway(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            self._answer("application/json", json.dumps({"service": "hachi-gateway"}))
        elif os.environ.get("FAKE_API_ONLY"):
            self._answer("application/json", "{}")
        else:
            self._answer("text/html; charset=utf-8", "<title>Hachi</title>")

    def _answer(self, content_type: str, body: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        """Keep the output for what the tests look for."""


def save_and_leave(_number: int, _frame: object) -> None:
    (FOLDER / "saved").touch()
    sys.exit(0)


with (FOLDER / "starts").open("a") as starts:
    starts.write(f"{os.getpid()}\n")
if message := os.environ.get("FAKE_FAILURE"):
    sys.exit(message)
time.sleep(float(os.environ.get("FAKE_DELAY", "0")))
signal.signal(signal.SIGTERM, save_and_leave)
while (FOLDER / "hold").exists() and "--no-require-key" in sys.argv:  # Only the app's own waits.
    threading.Event().wait(0.01)
ThreadingHTTPServer(("127.0.0.1", PORT), Gateway).serve_forever()
