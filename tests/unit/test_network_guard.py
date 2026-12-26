"""The test suite stays on this computer (BB-645)."""

from __future__ import annotations

import socket
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from tests.network import PUBLIC_ADDRESS, no_outside_connections


def test_a_handled_attempt_to_reach_another_computer_still_fails() -> None:
    with pytest.raises(AssertionError, match=f"{PUBLIC_ADDRESS} port 443"):
        with no_outside_connections():
            with pytest.raises(httpx.ConnectError):
                httpx.get("https://api.example.com/v1")


def test_a_literal_address_is_refused_too() -> None:
    with pytest.raises(AssertionError, match="192.0.2.7 port 80"):
        with no_outside_connections(), socket.socket() as connection:
            assert connection.connect_ex(("192.0.2.7", 80)) != 0


def test_a_page_for_the_browser_of_the_person_is_refused() -> None:
    with pytest.raises(AssertionError, match="a browser with https://accounts.example.com"):
        with no_outside_connections():
            assert not webbrowser.open_new_tab("https://accounts.example.com")


def test_names_resolve_without_a_network() -> None:
    assert socket.gethostbyname("localhost") == "127.0.0.1"
    [found, *_] = socket.getaddrinfo("api.example.com", 443, type=socket.SOCK_STREAM)
    assert found[4] == (PUBLIC_ADDRESS, 443)
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("nowhere.invalid", 443)


def test_servers_on_this_computer_can_be_reached() -> None:
    with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        with no_outside_connections(), socket.create_connection(server.server_address[:2]):
            pass
