"""IntegrationRuntime logs an integration it can't set up or close, and keeps going."""

from __future__ import annotations

import logging
import smtplib
from typing import TYPE_CHECKING

from hachi.integrations.runtime import IntegrationRuntime
from hachi.og_engine.parser import OGNode

if TYPE_CHECKING:
    import pytest


def _runtime_with_smtp_credentials() -> IntegrationRuntime:
    runtime = IntegrationRuntime()
    runtime.load_env_node(
        OGNode(name="env", role="env", dense="MAIL=me@example.com\nPASS=app-password")
    )
    return runtime


def _smtp_node() -> OGNode:
    return OGNode(
        name="mail",
        role="integration",
        config={"type": "smtp", "auth_email_key": "MAIL", "auth_password_key": "PASS"},
    )


def test_unknown_type_is_skipped_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    runtime = IntegrationRuntime()
    node = OGNode(name="odd", role="integration", config={"type": "ftp"})

    with caplog.at_level(logging.WARNING, logger="hachi.integrations.runtime"):
        assert runtime.setup_integration(node) is False

    assert [r.getMessage() for r in caplog.records] == [
        "Integration odd has unknown type 'ftp'; skipping it"
    ]


def test_http_without_base_url_is_skipped_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    runtime = IntegrationRuntime()
    node = OGNode(name="api", role="integration", config={"type": "http"})

    with caplog.at_level(logging.WARNING, logger="hachi.integrations.runtime"):
        assert runtime.setup_integration(node) is False

    assert [r.getMessage() for r in caplog.records] == [
        "Integration api has no base_url; skipping it"
    ]


def test_a_connection_error_is_logged_with_its_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> smtplib.SMTP:
        raise ConnectionRefusedError("no SMTP server")

    monkeypatch.setattr("hachi.integrations.runtime.smtplib.SMTP", refuse)
    runtime = _runtime_with_smtp_credentials()

    with caplog.at_level(logging.WARNING, logger="hachi.integrations.runtime"):
        assert runtime.setup_integration(_smtp_node()) is False

    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "Integration mail failed to connect"
    assert record.exc_info is not None


class _FakeSMTP:
    """An SMTP connection that records quit; the one to ``broken.example`` fails to quit."""

    opened: list[_FakeSMTP] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host
        self.quit_called = False
        _FakeSMTP.opened.append(self)

    def starttls(self) -> None:
        pass

    def login(self, user: str, password: str) -> None:
        pass

    def quit(self) -> None:
        self.quit_called = True
        if self.host == "broken.example":
            raise OSError("socket already gone")


class _Registry:
    def __init__(self) -> None:
        self.names: list[str] = []

    def register(self, schema: dict[str, object], handler: object) -> None:
        self.names.append(str(schema["name"]))


def _smtp_node_for(name: str, host: str) -> OGNode:
    return OGNode(
        name=name,
        role="integration",
        config={
            "type": "smtp",
            "host": host,
            "auth_email_key": "MAIL",
            "auth_password_key": "PASS",
        },
        tool_def={"name": f"send_{name}", "params": "to, subject, body"},
    )


def test_shutdown_logs_a_connection_that_fails_to_close_and_closes_the_rest(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(_FakeSMTP, "opened", [])
    monkeypatch.setattr("hachi.integrations.runtime.smtplib.SMTP", _FakeSMTP)
    runtime = _runtime_with_smtp_credentials()
    assert runtime.setup_integration(_smtp_node_for("broken", "broken.example"))
    assert runtime.setup_integration(_smtp_node_for("healthy", "healthy.example"))

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hachi.integrations.runtime"):
        runtime.shutdown()

    assert [(c.host, c.quit_called) for c in _FakeSMTP.opened] == [
        ("broken.example", True),
        ("healthy.example", True),
    ]
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings == ["Integration broken failed to close"]
    registry = _Registry()
    runtime.register_tools(registry)  # type: ignore[arg-type]  # a recording stand-in
    assert registry.names == []
