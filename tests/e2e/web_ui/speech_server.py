"""A stand-in for the servers that hear and speak, also for the real address of ElevenLabs."""

from __future__ import annotations

import datetime
import json
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tests.e2e.web_ui.served import PUBLIC_SERVER

if TYPE_CHECKING:
    from pathlib import Path

ELEVENLABS = "api.elevenlabs.io"
KEY = "key-for-speech"
# An MP3 of about one second, in which nothing is heard: 40 frames without any sound.
SILENCE = (b"\xff\xfb\x90\x00" + bytes(413)) * 40


@dataclass(frozen=True)
class SpeechRequest:
    """One request that arrived."""

    path: str
    key: str
    body: bytes


class SpeechServer(ThreadingHTTPServer):
    """Answers a recording with `heard`, and a text with a second of silence.

    The gateway has it as its proxy, so it gets each call to `PUBLIC_SERVER` and ElevenLabs.
    """

    daemon_threads = True

    def __init__(self, folder: Path) -> None:
        super().__init__(("127.0.0.1", 0), _SpeechHandler)
        self.heard = "What is on my list?"
        self.requests: list[SpeechRequest] = []
        self.certificate = folder / "elevenlabs.pem"
        _write_certificate(self.certificate)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(self.certificate)

    @property
    def variables(self) -> dict[str, str]:
        """The environment that lets the gateway use this server for all speech."""
        address = f"http://127.0.0.1:{self.server_port}"
        return {
            "HACHI_STT_BASE_URL": PUBLIC_SERVER,
            "HACHI_STT_API_KEY": KEY,
            "HACHI_TTS_BASE_URL": PUBLIC_SERVER,
            "HACHI_TTS_API_KEY": KEY,
            "HTTP_PROXY": address,
            "HTTPS_PROXY": address,
            "SSL_CERT_FILE": str(self.certificate),
        }


class _SpeechHandler(BaseHTTPRequestHandler):
    server: SpeechServer

    def do_CONNECT(self) -> None:
        """Take the place of ElevenLabs, and refuse a tunnel to anyone else."""
        if self.path != f"{ELEVENLABS}:443":
            self.server.requests.append(SpeechRequest(self.path, "", b""))
            self.send_error(502)
            return
        self.send_response(200)
        self.end_headers()
        self.connection = self.server.tls.wrap_socket(self.connection, server_side=True)
        self.rfile = self.connection.makefile("rb")
        self.wfile = self.connection.makefile("wb", buffering=0)
        self.handle_one_request()
        self.close_connection = True

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        key = self.headers.get("xi-api-key") or self.headers.get("Authorization", "")
        request = SpeechRequest(urlsplit(self.path).path, key.removeprefix("Bearer "), body)
        self.server.requests.append(request)
        is_recording = self.path.endswith("/transcriptions")
        answer = json.dumps({"text": self.server.heard}).encode() if is_recording else SILENCE
        self.send_response(200)
        self.send_header("Content-Type", "application/json" if is_recording else "audio/mpeg")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


def _write_certificate(file: Path) -> None:
    """Make a certificate for ElevenLabs that only a client trusts that is told to."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ELEVENLABS)])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(ELEVENLABS)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )


@contextmanager
def running_speech_server(folder: Path) -> Iterator[SpeechServer]:
    """Run a server until the block ends, with its certificate in *folder*."""
    server = SpeechServer(folder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
