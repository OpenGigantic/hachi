"""The shared TLS context checks certificates as httpx's own does, and nothing changes it."""

from __future__ import annotations

import ssl
from pathlib import Path

import httpx
import pytest

from hachi.core.llm._shared_tls import choose_verification


@pytest.fixture(autouse=True)
def _no_certificates_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "SSLKEYLOGFILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def one_authority(tmp_path: Path) -> Path:
    """A file with the first certificate that httpx trusts."""
    first = httpx.create_ssl_context().get_ca_certs(binary_form=True)[0]
    path = tmp_path / "one.pem"
    path.write_text(ssl.DER_cert_to_PEM_cert(first))
    return path


def _shared() -> ssl.SSLContext:
    context = choose_verification()
    assert isinstance(context, ssl.SSLContext)
    return context


def _describe(context: ssl.SSLContext) -> dict[str, object]:
    """Return everything that decides which servers and which encryption a context accepts."""
    return {
        "protocol": context.protocol,
        "verify_mode": context.verify_mode,
        "verify_flags": context.verify_flags,
        "check_hostname": context.check_hostname,
        "hostname_checks_common_name": context.hostname_checks_common_name,
        "options": context.options,
        "minimum_version": context.minimum_version,
        "maximum_version": context.maximum_version,
        "security_level": context.security_level,
        "post_handshake_auth": context.post_handshake_auth,
        "ciphers": [cipher["name"] for cipher in context.get_ciphers()],
        "authorities": sorted(context.get_ca_certs(binary_form=True)),
    }


@pytest.mark.parametrize("has_own_file", [False, True], ids=["own-certificates", "a-file"])
def test_it_is_as_strict_as_the_context_of_httpx(
    has_own_file: bool, one_authority: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if has_own_file:
        monkeypatch.setenv("SSL_CERT_FILE", str(one_authority))

    expected = _describe(httpx.create_ssl_context())

    assert _describe(_shared()) == expected
    assert expected["verify_mode"] is ssl.CERT_REQUIRED
    assert expected["check_hostname"] is True


def test_the_file_wins_over_the_folder(
    one_authority: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(one_authority))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))

    assert _describe(_shared()) == _describe(httpx.create_ssl_context())


@pytest.mark.parametrize("name", ["SSL_CERT_DIR", "SSLKEYLOGFILE"])
def test_httpx_builds_the_context_when_it_can_not_be_shared(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, str(tmp_path / "x"))

    assert choose_verification() is True


def test_a_client_can_not_change_the_protocols() -> None:
    """BB-1460: a change frees memory that a connection in another thread can be reading."""
    context = _shared()

    context.set_alpn_protocols(["http/1.1"])  # As httpcore does for each connection.
    with pytest.raises(ValueError, match=r"only http/1\.1"):
        context.set_alpn_protocols(["http/1.1", "h2"])
