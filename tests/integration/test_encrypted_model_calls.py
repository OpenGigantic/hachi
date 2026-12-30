"""Model calls over HTTPS: whom a client trusts, and what its trusted certificates cost.

The server on this machine has a certificate from an authority that only these tests know.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import ssl
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from hachi.core.llm import AnthropicClient, BaseLLMClient, Message, OpenAICompatibleClient
from tests.integration.model_server import ModelServer

_VARIABLES = ("SSL_CERT_FILE", "SSL_CERT_DIR", "SSLKEYLOGFILE", "HTTPS_PROXY", "ALL_PROXY")

Build = Callable[[str], BaseLLMClient]


@dataclass(frozen=True)
class _Authority:
    """A certificate authority that signs for servers on this machine."""

    certificate: x509.Certificate
    key: ec.EllipticCurvePrivateKey

    @property
    def pem(self) -> bytes:
        return self.certificate.public_bytes(serialization.Encoding.PEM)

    @property
    def file_name(self) -> str:
        """The name by which OpenSSL finds the certificate in a folder.

        It is a hash of the subject without its outer DER header. OpenSSL lowers the case
        first, so the names here have no capitals.
        """
        digest = hashlib.sha1(self.certificate.subject.public_bytes()[2:]).digest()
        return f"{int.from_bytes(digest[:4], 'little'):08x}.0"

    def sign_for(self, host: x509.GeneralName, path: Path) -> Path:
        """Write a certificate for *host* with its key to *path*."""
        key = ec.generate_private_key(ec.SECP256R1())
        unsigned = _describe("a server", self.certificate.subject, key).add_extension(
            x509.SubjectAlternativeName([host]), critical=False
        )
        issuer = x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key())
        signed = unsigned.add_extension(issuer, critical=False).sign(self.key, hashes.SHA256())
        path.write_bytes(
            signed.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return path


def _describe(
    name: str, issuer: x509.Name | None, key: ec.EllipticCurvePrivateKey
) -> x509.CertificateBuilder:
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer or subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
    )


def _new_authority(name: str) -> _Authority:
    key = ec.generate_private_key(ec.SECP256R1())
    usage = x509.KeyUsage(
        digital_signature=True,
        key_cert_sign=True,
        crl_sign=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        encipher_only=False,
        decipher_only=False,
    )
    certificate = (
        _describe(name, None, key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(usage, critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return _Authority(certificate, key)


@pytest.fixture(autouse=True)
def _no_certificates_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


@pytest.fixture(scope="module")
def authority() -> _Authority:
    return _new_authority("the authority of the test server")


@pytest.fixture(scope="module")
def stranger() -> _Authority:
    return _new_authority("another authority")


@pytest.fixture
def trusted(authority: _Authority, tmp_path: Path) -> Path:
    """A file with the certificate of the server's authority."""
    path = tmp_path / "trusted.pem"
    path.write_bytes(authority.pem)
    return path


@pytest.fixture
def start_https(authority: _Authority, tmp_path: Path) -> Iterator[Callable[..., ModelServer]]:
    """Return a function that starts a model server with a certificate for *host*."""
    running: list[tuple[ModelServer, threading.Thread]] = []

    def _start(host: x509.GeneralName | None = None) -> ModelServer:
        host = host or x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(authority.sign_for(host, tmp_path / "server.pem"))
        context.set_alpn_protocols(["h2", "http/1.1"])
        server = ModelServer()
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        running.append((server, thread))
        return server

    yield _start
    for server, thread in running:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def server(start_https: Callable[..., ModelServer]) -> ModelServer:
    return start_https()


def _openai(address: str) -> BaseLLMClient:
    return OpenAICompatibleClient(f"{address}/v1", "a-model", api_key="k")


def _anthropic(address: str) -> BaseLLMClient:
    client = AnthropicClient("k", "a-model", base_url=address)
    client.client = client.client.with_options(max_retries=0)
    return client


every_client = pytest.mark.parametrize(
    "build", [_openai, _anthropic], ids=["openai-compatible", "anthropic"]
)


def _ask(build: Build, server: ModelServer) -> str:
    """Ask the server with a new client, as each turn does."""
    client = build(f"https://127.0.0.1:{server.server_port}")
    return client.generate([Message(role="user", content="hello")]).content


def _assert_refused(build: Build, server: ModelServer) -> None:
    """Check that a new client ends the call over the certificate, before it sends anything."""
    received = len(server.requests)
    with pytest.raises(Exception) as caught:  # Each client has its own error for this.
        _ask(build, server)
    reasons = [str(caught.value), str(caught.value.__cause__)]
    assert any("CERTIFICATE_VERIFY_FAILED" in reason for reason in reasons), reasons
    assert len(server.requests) == received


@every_client
def test_new_clients_do_not_load_the_certificates_again(
    build: Build, monkeypatch: pytest.MonkeyPatch, trusted: Path
) -> None:
    """BB-1460: every client loaded all authorities, about three times for each turn."""
    loads: list[object] = []
    load = ssl.SSLContext.load_verify_locations

    def _count(self: ssl.SSLContext, *args: str | None, **kwargs: str | None) -> None:
        loads.append(self)
        load(self, *args, **kwargs)

    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", _count)
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))

    for _ in range(5):
        build("https://127.0.0.1:1")

    assert len(loads) == 1


@every_client
def test_a_server_of_a_trusted_authority_is_accepted(
    build: Build, server: ModelServer, monkeypatch: pytest.MonkeyPatch, trusted: Path
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))

    assert _ask(build, server)
    assert len(server.requests) == 1


@every_client
def test_a_server_of_an_unknown_authority_is_refused(build: Build, server: ModelServer) -> None:
    _assert_refused(build, server)


@every_client
def test_a_server_with_a_certificate_for_another_host_is_refused(
    build: Build,
    start_https: Callable[..., ModelServer],
    monkeypatch: pytest.MonkeyPatch,
    trusted: Path,
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))

    _assert_refused(build, start_https(x509.DNSName("elsewhere.test")))


@every_client
def test_a_new_client_follows_a_changed_variable(
    build: Build,
    server: ModelServer,
    monkeypatch: pytest.MonkeyPatch,
    trusted: Path,
    stranger: _Authority,
    tmp_path: Path,
) -> None:
    other = tmp_path / "other.pem"
    other.write_bytes(stranger.pem)

    _assert_refused(build, server)
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))
    assert _ask(build, server)
    monkeypatch.setenv("SSL_CERT_FILE", str(other))
    _assert_refused(build, server)
    monkeypatch.delenv("SSL_CERT_FILE")
    _assert_refused(build, server)


@every_client
def test_a_new_client_follows_a_changed_file(
    build: Build,
    server: ModelServer,
    monkeypatch: pytest.MonkeyPatch,
    trusted: Path,
    stranger: _Authority,
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))
    assert _ask(build, server)

    trusted.write_bytes(stranger.pem)

    _assert_refused(build, server)


@every_client
def test_a_new_client_follows_a_changed_folder(
    build: Build,
    server: ModelServer,
    monkeypatch: pytest.MonkeyPatch,
    authority: _Authority,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "authorities"
    folder.mkdir()
    certificate = folder / authority.file_name
    certificate.write_bytes(authority.pem)
    monkeypatch.setenv("SSL_CERT_DIR", str(folder))
    assert _ask(build, server)

    certificate.unlink()

    _assert_refused(build, server)


@every_client
def test_a_missing_certificate_file_is_an_error(
    build: Build, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.pem"))

    with pytest.raises(FileNotFoundError):
        build("https://127.0.0.1:1")


def test_clients_in_many_threads_connect_at_once(
    server: ModelServer, monkeypatch: pytest.MonkeyPatch, trusted: Path
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))

    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda build: _ask(build, server), [_openai, _anthropic] * 20))

    assert all(answers)
    assert len(server.requests) == 40
