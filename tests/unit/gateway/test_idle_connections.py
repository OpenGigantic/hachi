"""How long the gateway keeps a connection that nothing is sent on (BB-1478)."""

from __future__ import annotations

import socket
import threading

import pytest
import uvicorn
from fastapi import FastAPI

from hachi.gateway._startup import GatewayStartup

LONGEST_IDLE_TIME_OF_A_BROWSER = 300  # Chromium's. WebKit closes one after 30 seconds.


def test_a_browser_closes_an_idle_connection_before_the_gateway_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-1478: a write that left as the gateway closed its connection was lost."""
    served: list[uvicorn.Config] = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda server, **_: served.append(server.config))
    startup = GatewayStartup("127.0.0.1", 0, timeout_seconds=1)

    startup.serve(FastAPI())
    startup.close()

    assert served[0].timeout_keep_alive > LONGEST_IDLE_TIME_OF_A_BROWSER


def test_an_idle_connection_does_not_hold_up_a_stop() -> None:
    startup = GatewayStartup("127.0.0.1", 0, timeout_seconds=20)
    server = threading.Thread(target=startup.serve, args=(FastAPI(),))
    server.start()
    with socket.create_connection(("127.0.0.1", startup.wait()), timeout=20) as idle:
        idle.sendall(b"GET /openapi.json HTTP/1.1\r\nhost: hachi\r\n\r\n")
        assert idle.recv(65_536).startswith(b"HTTP/1.1 200")

        startup.stop()
        server.join(timeout=20)

        assert not server.is_alive()
        while idle.recv(65_536):  # The rest of the answer, and then the end.
            pass
