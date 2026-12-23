"""A failing agent shutdown or webhook dispatch is logged and doesn't stop the rest."""

from __future__ import annotations

import http.client
import json
import logging
import threading
from typing import TYPE_CHECKING

from hachi.channels.runner import GatewaySessionRunner
from hachi.channels.whatsapp import WhatsAppWebhookServer

if TYPE_CHECKING:
    import pytest

    from hachi.channels import InboundMessage


class _Agent:
    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.stopped = False

    def chat(self, text: str) -> str:
        return text

    def shutdown(self) -> None:
        self.stopped = True
        if self.fail:
            raise RuntimeError("agent would not stop")


def test_runner_shutdown_logs_a_failing_agent_and_stops_the_rest(
    caplog: pytest.LogCaptureFixture,
) -> None:
    agents = iter([_Agent(fail=True), _Agent(fail=False)])
    booted: list[_Agent] = []

    def boot() -> _Agent:
        agent = next(agents)
        booted.append(agent)
        return agent

    runner = GatewaySessionRunner(boot)  # type: ignore[arg-type]
    runner("telegram:1", "hi")
    runner("telegram:2", "hi")

    with caplog.at_level(logging.ERROR, logger="hachi.channels.runner"):
        runner.shutdown()

    assert [agent.stopped for agent in booted] == [True, True]
    [record] = caplog.records
    assert record.getMessage() == "A channel agent session failed to shut down"
    assert record.exc_info is not None


def _meta_body(*texts: str) -> bytes:
    messages = [
        {"from": f"1555000000{i}", "type": "text", "text": {"body": text}}
        for i, text in enumerate(texts)
    ]
    return json.dumps(
        {
            "object": "whatsapp_business_account",
            "entry": [{"changes": [{"value": {"messages": messages, "contacts": []}}]}],
        }
    ).encode()


def test_webhook_logs_a_failed_dispatch_and_delivers_the_rest(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[str] = []

    def dispatcher(message: InboundMessage) -> None:
        if message.text == "boom":
            raise RuntimeError("agent failed")
        seen.append(message.text)

    server = WhatsAppWebhookServer(host="127.0.0.1", port=0, dispatcher=dispatcher)
    server.allow_unsigned = True
    server.allow_all_when_no_allowlist = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        with caplog.at_level(logging.ERROR, logger="hachi.channels.whatsapp"):
            conn.request(
                "POST",
                "/",
                body=_meta_body("boom", "fine"),
                headers={"Content-Type": "application/json"},
            )
            status = conn.getresponse().status
    finally:
        server.shutdown()
        server.server_close()

    assert status == 200
    assert seen == ["fine"]
    assert [r.getMessage() for r in caplog.records] == [
        "WhatsApp dispatcher failed on an inbound message"
    ]
