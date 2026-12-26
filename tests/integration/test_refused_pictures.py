"""A chat goes on after its model's provider refuses a picture, in whatever way (BB-789)."""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

import pytest

from hachi.core.llm import AnthropicClient, Message, OpenAICompatibleClient
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure
from tests.integration.test_chat_provider import MAY_READ, PIXEL, Boot, image

__all__ = ["image"]  # A fixture.

pytestmark = pytest.mark.usefixtures("decoy")

_PICTURE = "data:image"  # Once in a request for each picture, in OpenAI's format.
_CLAUDE_PICTURE = '"media_type"'


def _error(message: str, **more: object) -> str:
    return json.dumps({"error": {"message": message, **more}})


_WAYS = {
    "too large": (413, _error("Request Entity Too Large")),
    "no part for pictures": (500, _error("image input is not supported - hint: mmproj")),
    "not allowed": (403, _error("The model isn't allowed to take images")),
    "in the stream": (200, f"data: {_error('No image input', code=400)}\n\n"),
    "in the stream, without a status": (200, f"data: {_error('No image input')}\n\n"),
}


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hachi.core.agent._loop._LLM_RETRY_BASE_DELAY", 0.01)


def _look(session: AgentSession, server: ModelServer, path: Path) -> str:
    server.calls = [{"name": "view_image", "input": {"path": str(path)}}]
    return session.chat("What does the picture show?")


def _pictures(server: ModelServer) -> list[int]:
    """Return how many pictures each request of the chat had."""
    return [request["body"].count(_PICTURE) for request in server.requests if request["stream"]]


def _second(image: Path) -> Path:
    path = image.with_name("second.png")
    path.write_bytes(PIXEL + b"\0")
    return path


@pytest.mark.parametrize("way", _WAYS)
def test_the_next_message_is_answered(
    chosen: ModelServer, boot: Boot, image: Path, way: str
) -> None:
    chosen.refuses, chosen.refusal = _PICTURE, _WAYS[way]
    configure(chosen, "openai-compatible", "mine", more=MAY_READ)
    session = boot()
    if "without a status" in way:  # It could be any failure, so the first one is shown.
        with pytest.raises(Exception, match="No image input"):
            _look(session, chosen, image)
    else:
        assert _look(session, chosen, image) == "Noted."

    assert session.chat("Never mind. What is 2+2?") == "Noted."
    assert "refused this picture" in chosen.last_chat["body"]


def test_a_chat_with_claude_goes_on_too(chosen: ModelServer) -> None:
    chosen.refuses, chosen.refusal = _CLAUDE_PICTURE, (400, _error("Could not process image"))
    client = AnthropicClient("key", "claude-opus-5-6", base_url=chosen.url)
    source = {"type": "base64", "media_type": "image/png", "data": "AAAA"}
    result = {"type": "tool_result", "tool_use_id": "a"}
    look = {**result, "content": [{"type": "image", "source": source}]}
    chat = [Message(role="user", content=[look])]

    assert "".join(client.generate_stream(chat)) == "Noted."
    client.generate(chat)

    assert [r["body"].count(_CLAUDE_PICTURE) for r in chosen.requests] == [1, 0, 0]
    assert "refused this picture" in chosen.requests[-1]["body"]


def test_a_refused_picture_is_not_sent_again_with_later_messages(
    chosen: ModelServer, boot: Boot, image: Path
) -> None:
    chosen.refuses = _PICTURE
    configure(chosen, "openai-compatible", "mine", more=MAY_READ)
    session = boot()

    _look(session, chosen, image)
    session.chat("And now?")
    session.chat("And now?")

    assert _pictures(chosen) == [0, 1, 0, 0, 0]


def test_a_good_picture_stays_in_sight_after_a_bad_one(
    chosen: ModelServer, boot: Boot, image: Path
) -> None:
    configure(chosen, "openai-compatible", "mine", more=MAY_READ)
    session = boot()
    _look(session, chosen, image)
    chosen.refuses = "RU5ErkJgggAAAA"  # Only in the second picture.
    bad = image.with_name("bad.png")
    bad.write_bytes(PIXEL + bytes(8))
    _look(session, chosen, bad)

    session.chat("What was in the first picture?")

    assert _pictures(chosen)[-1] == 1
    assert chosen.last_chat["body"].count("refused this picture") == 1


def test_a_provider_that_takes_one_picture_gets_the_newest(
    chosen: ModelServer, boot: Boot, image: Path
) -> None:
    chosen.refuses, chosen.takes = _PICTURE, 1
    chosen.refusal = (400, _error("At most 1 image(s) may be provided in one request."))
    configure(chosen, "openai-compatible", "mine", more=MAY_READ)
    session = boot()
    _look(session, chosen, image)
    _look(session, chosen, _second(image))
    session.chat("And now?")

    assert _pictures(chosen) == [0, 1, 1, 2, 1, 1]
    body = chosen.last_chat["body"]
    assert "refused this picture" not in body
    assert "takes only one picture at a time" in body

    _look(session, chosen, image)  # The first one again, which now is the newest.

    assert _pictures(chosen)[-1] == 1
    assert "refused this picture" not in chosen.last_chat["body"]


def test_a_failure_of_the_server_does_not_count_against_a_picture(
    chosen: ModelServer, boot: Boot, image: Path
) -> None:
    configure(chosen, "openai-compatible", "mine", more=MAY_READ)
    session = boot()
    _look(session, chosen, image)
    chosen.raw = (500, {}, _error("The server is overloaded."))
    with pytest.raises(Exception, match="500"):
        session.chat("And now?")
    chosen.raw = None

    session.chat("And now?")

    assert _pictures(chosen)[-1] == 1


def test_a_picture_is_not_refused_when_the_second_try_breaks_off() -> None:
    """The connection ends during the try without the picture, so nothing is known yet."""
    seen: list[bytes] = []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        client = OpenAICompatibleClient(
            f"http://127.0.0.1:{listener.getsockname()[1]}/v1", "mine", "key"
        )
        picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
        message = Message(role="user", content=[picture])

        def _serve() -> None:
            refusal = b"HTTP/1.1 400 Bad\r\nConnection: close\r\nContent-Length: 2\r\n\r\n{}"
            for answer in (refusal, b"", b""):
                connection, _address = listener.accept()
                with connection, connection.makefile("rb") as request:
                    size = 0
                    while (line := request.readline().lower()).strip():
                        if line.startswith(b"content-length:"):
                            size = int(line.split(b":")[1])
                    seen.append(request.read(size))
                    connection.sendall(answer)

        server = threading.Thread(target=_serve)
        server.start()
        for _ in range(2):
            with pytest.raises(Exception, match="disconnected|400|reset"):
                client.generate([message])
        server.join(timeout=10)

    assert [b"data:image" in request for request in seen] == [True, False, True]
