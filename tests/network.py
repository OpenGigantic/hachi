"""Keep the test suite on this computer.

Every name of another computer resolves to one public address, so code that looks up a
server before it calls it works without a network. Nothing can connect to that address, or to
any other computer, and a test that tries fails, also when Hachi handles the error.
The same is true for a page that Hachi would open in the browser of the person.
"""

from __future__ import annotations

import errno
import ipaddress
import socket
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

# The address that tests give to a server on the internet. No request ever reaches it.
PUBLIC_ADDRESS = "93.184.216.34"

_look_up = socket.getaddrinfo
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_attempts: list[str] = []


def stay_on_this_computer() -> None:
    """Refuse connections to other computers and pages for the browser in this process."""
    socket.getaddrinfo = _look_up_without_network
    socket.socket.connect = _connect_here  # type: ignore[method-assign]
    socket.socket.connect_ex = _connect_ex_here  # type: ignore[method-assign]
    webbrowser.open = _open_no_browser


@contextmanager
def no_outside_connections() -> Iterator[None]:
    """Fail when the code inside tries to reach another computer or to open the browser."""
    _attempts.clear()
    yield
    attempts = sorted(set(_attempts))
    _attempts.clear()
    if attempts:
        raise AssertionError(
            f"This test tried to reach something outside: {', '.join(attempts)}. "
            "Give it a stand-in for that."
        )


def _look_up_without_network(host: Any, *args: Any, **kwargs: Any) -> list[Any]:
    name = host.decode() if isinstance(host, bytes) else host
    if name and not _is_here(name) and not _is_address(name):
        if name.endswith(".invalid"):
            raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")
        host = PUBLIC_ADDRESS
    return _look_up(host, *args, **kwargs)


def _connect_here(self: socket.socket, address: Any) -> None:
    if _refuses(self, address):
        raise OSError(errno.ENETUNREACH, "Network is unreachable")
    _connect(self, address)


def _connect_ex_here(self: socket.socket, address: Any) -> int:
    return errno.ENETUNREACH if _refuses(self, address) else _connect_ex(self, address)


def _open_no_browser(url: str, new: int = 0, autoraise: bool = True) -> bool:
    _attempts.append(f"a browser with {url}")
    return False


def _refuses(connection: socket.socket, address: Any) -> bool:
    """Note an attempt to reach another computer, and return whether this is one.

    A datagram socket sends nothing when it connects. Programs use that to learn their own address.
    """
    is_internet = connection.family in (socket.AF_INET, socket.AF_INET6)
    if not is_internet or connection.type != socket.SOCK_STREAM or _is_here(address[0]):
        return False
    _attempts.append(f"{address[0]} port {address[1]}")
    return True


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    return True


def _is_here(host: str) -> bool:
    """Return whether *host* is this computer."""
    if host in ("", "localhost", socket.gethostname()) or host.endswith(".localhost"):
        return True
    if not _is_address(host):
        return False
    address = ipaddress.ip_address(host.split("%")[0])
    return address.is_loopback or address.is_unspecified
