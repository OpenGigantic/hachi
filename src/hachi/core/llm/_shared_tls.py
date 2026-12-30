"""The TLS context that the HTTP clients for models share.

A context holds every certificate authority that it trusts. Hachi builds a few clients for
each turn, and a context for each of them would load all authorities again (BB-1460).
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from hachi.core.config import read_env

if TYPE_CHECKING:
    from collections.abc import Iterable

_PROTOCOLS = ["http/1.1"]


@dataclass(frozen=True, slots=True)
class _CertificateFile:
    """A file of certificate authorities. Another version of the file is another value."""

    path: str
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int


def choose_verification() -> ssl.SSLContext | bool:
    """Return the ``verify`` setting for a new HTTP client, which trusts whom httpx trusts.

    Like httpx, it reads ``SSL_CERT_FILE`` and ``SSL_CERT_DIR`` each time, so a new client
    follows a changed variable or file. The certificates that come with httpx are the
    exception: an update of their package counts after a restart.

    Returns:
        The shared context, or True when httpx has to build one for this client alone.
    """
    if read_env("SSLKEYLOGFILE"):
        return True  # Python makes every new context write its keys to this file.
    path = read_env("SSL_CERT_FILE")
    if not path:
        # A context keeps each certificate that it found in a folder, also a deleted one.
        return True if read_env("SSL_CERT_DIR") else _build_context(None)
    try:
        info = Path(path).stat()
    except OSError:
        return True  # httpx raises the error for a file that it can't read.
    file = _CertificateFile(
        path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    )
    return _build_context(file)


# The cache holds no state that a caller could change: a context depends only on the version
# of the file, and it is the same for every client, because nothing changes it afterward.
@lru_cache(maxsize=1)
def _build_context(file: _CertificateFile | None) -> ssl.SSLContext:
    """Build a context as httpx does, for *file* or for the certificates that httpx brings."""
    if file is None:
        context = httpx.create_ssl_context(trust_env=False)
    else:
        context = ssl.create_default_context(cafile=file.path)
    context.set_alpn_protocols(_PROTOCOLS)
    # httpcore sets the protocols again for each connection. OpenSSL frees the old list then,
    # which another thread can be copying for its own connection.
    context.set_alpn_protocols = _keep_protocols  # type: ignore[method-assign]
    return context


def _keep_protocols(alpn_protocols: Iterable[str]) -> None:
    """Stand in for ``SSLContext.set_alpn_protocols``, and leave the shared context as it is.

    Raises:
        ValueError: If a client asks for other protocols than the context offers.
    """
    if list(alpn_protocols) != _PROTOCOLS:
        raise ValueError(f"The shared TLS context offers only {', '.join(_PROTOCOLS)}.")
