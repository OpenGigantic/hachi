"""Paid calls outside the model loop count toward the spend and stay under the caps (BB-384).

Tools, the voice routes, skill authoring, and ``hachi session retitle`` pay for calls of
their own. Each test runs the real entry point against a server on this machine.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime
from hachi.cli.main import app
from hachi.core.agent import SpendCapReachedError
from hachi.core.config import get_hachi_paths
from hachi.core.security import PermissionDecision, get_approval_registry, person_attached
from hachi.core.sessions import SessionStore
from hachi.gateway import voice_endpoints
from hachi.gateway.control_plane import GatewayControlPlane, GatewayUnavailableError
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.gateway.orchestrator import AgentSession, boot_agent
from tests.integration.model_server import ModelServer, configure
from tests.integration.test_background_spending import (
    PRICE_OF_A_CALL,
    PRICED,
    _finish_jobs,
    _spend,
    _spent_today,
)
from tests.integration.test_chat_provider import MAY_READ, _use_tool, image  # noqa: F401
from tests.integration.test_speech_provider import Network, network  # noqa: F401

Boot = Callable[[], AgentSession]

VOICE = '[voice]\nstt_api_key_env = "OPENAI_API_KEY"\ntts_api_key_env = "OPENAI_API_KEY"\n'
DAILY_CAP = "[limits]\nmax_daily_cost_usd = 1.0\n"
VISION = '[routing.capabilities]\nvision = ["gpt-4o"]\n'

TEXT = "x" * 10_000
PRICE_OF_TEXT = 0.15  # tts-1 costs $0.015 per 1,000 characters
RECORDING = b"0" * 960_000
PRICE_OF_RECORDING = 0.006  # a minute of 128 kbps audio with whisper-1

SPEECH_TOOLS = [
    pytest.param("speak_text", PRICE_OF_TEXT, id="speak_text"),
    pytest.param("transcribe_audio", PRICE_OF_RECORDING, id="transcribe_audio"),
    pytest.param("transcribe_and_summarize", PRICE_OF_RECORDING, id="transcribe_and_summarize"),
]


def _speech_tool(session: AgentSession, folder: Path, name: str) -> str:
    if name == "speak_text":
        return _use_tool(session, name, text=TEXT, path=str(folder / "out.mp3"))
    (folder / "note.mp3").write_bytes(RECORDING)
    return _use_tool(session, name, path=str(folder / "note.mp3"))


def _speak() -> object:
    return voice_endpoints.speak(TEXT)


def _speak_stream() -> object:
    return list(voice_endpoints.speak_stream(TEXT)[0])


def _transcribe() -> object:
    return voice_endpoints.transcribe(RECORDING, filename="a.mp3", content_type="audio/mpeg")


# --- Speech tools in a session ----------------------------------------------------------


@pytest.mark.parametrize(("name", "price"), SPEECH_TOOLS)
def test_a_speech_tool_counts_once(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    boot: Boot,
    image: Path,  # noqa: F811
    name: str,
    price: float,
) -> None:
    """BB-384: speech that the agent paid for was missing from the session and the ledger."""
    configure(chosen, *PRICED, more=VOICE + MAY_READ)
    session = boot()

    _speech_tool(session, image.parent, name)

    assert session.loop.cost_tracker is not None
    assert session.loop.cost_tracker.snapshot().estimated_cost_usd == pytest.approx(price)
    session.chat("hello")  # too short to be read for facts
    _finish_jobs()
    # The turn and the session's title are one call each.
    assert _spent_today() == pytest.approx(price + 2 * PRICE_OF_A_CALL)


@pytest.mark.parametrize(("name", "_price"), SPEECH_TOOLS)
def test_a_speech_tool_sends_nothing_past_the_daily_cap(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    boot: Boot,
    image: Path,  # noqa: F811
    name: str,
    _price: float,
) -> None:
    configure(chosen, *PRICED, more=VOICE + MAY_READ + DAILY_CAP)
    _spend(1.0)

    result = _speech_tool(boot(), image.parent, name)

    assert network.sent == []
    assert "limits.max_daily_cost_usd" in result


@pytest.mark.parametrize("period", ["session", "turn"])
def test_speech_counts_toward_the_caps_of_the_session(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    boot: Boot,
    image: Path,  # noqa: F811
    period: str,
) -> None:
    """The second text doesn't fit under the cap, because the first one counts."""
    cap = f"[limits]\nmax_{period}_cost_usd = 0.3\n"
    configure(chosen, *PRICED, more=VOICE + MAY_READ + cap)
    session = boot()
    session.chat("hello")  # starts the turn that the tool calls belong to

    first, second = (_speech_tool(session, image.parent, "speak_text") for _ in range(2))

    assert len(network.sent) == 1
    assert "Saved spoken audio" in first
    assert f"limits.max_{period}_cost_usd" in second
    assert "agent.max_tokens" not in second  # it doesn't limit speech


def _ask_for_tool(server: ModelServer, name: str, times: int = 1, **arguments: str) -> None:
    """Make the model call a tool in the next step of its turn, and then answer."""
    function = {"name": name, "arguments": json.dumps(arguments)}
    calls = [
        {"index": n, "id": f"call_{n}", "type": "function", "function": function}
        for n in range(times)
    ]
    choice = {"index": 0, "delta": {"tool_calls": calls}, "finish_reason": "tool_calls"}
    chunk = json.dumps({"choices": [choice]})
    stream = {"Content-Type": "text/event-stream"}
    replies = [(200, stream, f"data: {chunk}\n\ndata: [DONE]\n\n")]
    server.scripted = lambda request: replies.pop() if replies and request["stream"] else None


class _Person:
    """Answers every question of a session with one decision, and keeps the questions."""

    def __init__(self, action: Literal["allow_once", "deny"]) -> None:
        self.asked: list[dict[str, Any]] = []
        self._decision = PermissionDecision(action=action)

    def answer(self, event: str, payload: dict[str, Any]) -> None:
        """Decide a request as soon as the session announces it."""
        if event == "permission.requested":
            self.asked.append(payload)
            get_approval_registry().resolve(payload["request_id"], self._decision)


def _ask_a_person(person: _Person) -> None:
    """Run a turn that *person* started and watches."""
    session = boot_agent(person.answer, session_id="speech")
    try:
        with person_attached():
            session.chat("Read it to me.")
    finally:
        session.shutdown()


@pytest.mark.parametrize("asks", [False, True], ids=["the switch is off", "a person allowed it"])
@pytest.mark.parametrize("other_cap", ["", "session", "daily"])
def test_speech_follows_a_turn_that_may_go_over_its_cost_cap(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    image: Path,  # noqa: F811
    asks: bool,
    other_cap: str,
) -> None:
    """BB-1135: the turn's cap refused speech, although the turn itself could go on over it."""
    switches = f"[permissions.ask_before]\nspend_over_threshold = {str(asks).lower()}\n"
    caps = "[limits]\nmax_turn_cost_usd = 0.01\n"
    caps += f"max_{other_cap}_cost_usd = 0.14\n" if other_cap else ""
    configure(chosen, *PRICED, more=VOICE + MAY_READ + switches + "network_egress = false\n" + caps)
    _ask_for_tool(chosen, "speak_text", text=TEXT, path=str(image.parent / "out.mp3"))

    _ask_a_person(_Person("allow_once"))

    assert len(network.sent) == (0 if other_cap else 1)
    refusal = f"limits.max_{other_cap}_cost_usd"
    assert (refusal in chosen.last_chat["body"]) == bool(other_cap)


@pytest.mark.parametrize("action", ["allow_once", "deny"])
@pytest.mark.parametrize(("name", "price"), SPEECH_TOOLS)
def test_speech_that_would_go_over_the_cap_of_its_turn_asks(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    image: Path,  # noqa: F811
    name: str,
    price: float,
    action: Literal["allow_once", "deny"],
) -> None:
    """The model's own calls are free here, so only the speech reaches the cap."""
    more = VOICE + MAY_READ + "[permissions.ask_before]\nnetwork_egress = false\n"
    cap = f"[limits]\nmax_turn_cost_usd = {price / 2}\n"
    configure(chosen, "openai-compatible", "own-model", more=more + cap)
    (recording := image.parent / "note.mp3").write_bytes(RECORDING)
    speech = {"text": TEXT, "path": str(image.parent / "out.mp3")}
    _ask_for_tool(chosen, name, **(speech if name == "speak_text" else {"path": str(recording)}))
    person = _Person(action)

    _ask_a_person(person)

    [question] = person.asked
    assert "limits.max_turn_cost_usd" in json.dumps(question)
    assert len(network.sent) == (1 if action == "allow_once" else 0)


def test_two_texts_at_once_need_one_approval(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    image: Path,  # noqa: F811
) -> None:
    more = VOICE + MAY_READ + "[permissions.ask_before]\nnetwork_egress = false\n"
    cap = "[limits]\nmax_turn_cost_usd = 0.01\n"
    configure(chosen, "openai-compatible", "own-model", more=more + cap)
    _ask_for_tool(chosen, "speak_text", times=2, text=TEXT, path=str(image.parent / "out.mp3"))
    person = _Person("allow_once")

    _ask_a_person(person)

    assert (len(person.asked), len(network.sent)) == (1, 2)


def test_speech_that_nobody_can_allow_is_refused(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    boot: Boot,
    image: Path,  # noqa: F811
) -> None:
    more = VOICE + MAY_READ + "[permissions.ask_before]\nnetwork_egress = false\n"
    configure(chosen, *PRICED, more=more + "[limits]\nmax_turn_cost_usd = 0.14\n")
    _ask_for_tool(chosen, "speak_text", text=TEXT, path=str(image.parent / "out.mp3"))

    boot().chat("Read it to me.")

    assert network.sent == []
    assert "limits.max_turn_cost_usd" in chosen.last_chat["body"]


def test_speech_without_a_known_price_is_counted_as_free_with_a_warning(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    boot: Boot,
    image: Path,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Hachi doesn't invent a price, and says once that the cap can't stop these calls."""
    more = VOICE + 'tts_model = "gpt-4o-mini-tts"\n' + MAY_READ + DAILY_CAP
    configure(chosen, *PRICED, more=more)
    session = boot()

    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            _speech_tool(session, image.parent, "speak_text")

    assert len(network.sent) == 2
    assert session.loop.cost_tracker is not None
    spent = session.loop.cost_tracker.snapshot()
    assert (spent.call_count, spent.estimated_cost_usd) == (2, 0.0)
    [warning] = [r.message for r in caplog.records if "no price for gpt-4o-mini-tts" in r.message]
    assert "max_session_tokens" not in warning  # a token cap doesn't limit speech


# --- The voice routes -------------------------------------------------------------------


@pytest.mark.parametrize("call", [_speak, _speak_stream, _transcribe])
def test_a_voice_route_sends_nothing_past_the_daily_cap(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
    call: Callable[[], object],
) -> None:
    configure(chosen, *PRICED, more=VOICE + DAILY_CAP)
    _spend(1.0)

    with pytest.raises(SpendCapReachedError, match="limits.max_daily_cost_usd"):
        call()

    assert network.sent == []
    assert _spent_today() == pytest.approx(1.0)


def test_a_voice_route_tells_the_client_about_the_cap(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
) -> None:
    configure(chosen, *PRICED, more=VOICE + DAILY_CAP)
    _spend(1.0)

    with TestClient(create_gateway_app(GatewayControlPlane())) as client:
        answers = [
            client.post("/voice/speak", json={"text": "Hi"}),
            client.post("/voice/transcribe", files={"audio": ("a.mp3", RECORDING, "audio/mpeg")}),
        ]

    assert [answer.status_code for answer in answers] == [402, 402]
    assert all("limits.max_daily_cost_usd" in answer.text for answer in answers)


def test_speech_from_elevenlabs_counts_at_its_own_price(
    decoy: ModelServer,
    chosen: ModelServer,
    network: Network,  # noqa: F811
) -> None:
    """BB-384: it was counted at the price of OpenAI's tts-1, a twentieth of its own."""
    configure(chosen, *PRICED, more='[voice]\ntts_provider = "elevenlabs"\n')

    voice_endpoints.speak("x" * 1_000)

    assert _spent_today() == pytest.approx(0.30)


# --- An image for another model ---------------------------------------------------------


def _second_provider(server: ModelServer) -> str:
    return (
        '[providers.second]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
        f'base_url = "{server.url}/v1"\napi_key_env = "CHOSEN_KEY"\n'
    )


def test_an_image_for_another_model_counts_once(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    image: Path,  # noqa: F811
) -> None:
    more = MAY_READ + VISION + _second_provider(chosen)
    configure(chosen, "openai-compatible", "no-vision-model", more=more)
    session = boot()

    _use_tool(session, "view_image", path=str(image))
    session.chat("hello")  # too short to be read for facts
    _finish_jobs()

    # The chat model has no price, so the image is all that costs money.
    assert _spent_today() == pytest.approx(PRICE_OF_A_CALL)


@pytest.mark.parametrize("period", ["daily", "session", "turn"])
def test_an_image_is_not_sent_past_a_cap(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    image: Path,  # noqa: F811
    period: str,
) -> None:
    cap = f"[limits]\nmax_{period}_cost_usd = 0.001\n"
    more = MAY_READ + cap + VISION + _second_provider(chosen)
    configure(chosen, "openai-compatible", "no-vision-model", more=more)

    result = _use_tool(boot(), "view_image", path=str(image))

    assert chosen.requests == []
    assert f"limits.max_{period}_cost_usd" in result


def test_an_image_follows_a_turn_that_may_go_over_its_cost_cap(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    image: Path,  # noqa: F811
) -> None:
    """BB-1135: the chat's model is free here, so only the image could reach the cap."""
    more = "[permissions.ask_before]\nspend_over_threshold = false\nnetwork_egress = false\n"
    more += "[limits]\nmax_turn_cost_usd = 0.001\n" + VISION + _second_provider(chosen)
    configure(chosen, "openai-compatible", "no-vision-model", more=MAY_READ + more)
    _ask_for_tool(chosen, "view_image", path=str(image))

    boot().chat("What is in it?")

    assert "gpt-4o" in chosen.models


@pytest.mark.parametrize(
    ("answer", "other_cap"),
    [("allow_once", ""), ("deny", ""), ("allow_once", "session"), ("allow_once", "daily")],
)
def test_an_image_that_would_go_over_the_cap_of_its_turn_asks(
    decoy: ModelServer,
    chosen: ModelServer,
    image: Path,  # noqa: F811
    answer: Literal["allow_once", "deny"],
    other_cap: str,
) -> None:
    """BB-1098: it was refused without a question. No approval lifts the other caps."""
    more = "[permissions.ask_before]\nnetwork_egress = false\n"
    more += "[limits]\nmax_turn_cost_usd = 0.001\n"
    more += f"max_{other_cap}_cost_usd = 0.001\n" if other_cap else ""
    more += VISION + _second_provider(chosen)
    configure(chosen, "openai-compatible", "no-vision-model", more=MAY_READ + more)
    _ask_for_tool(chosen, "view_image", path=str(image))
    person = _Person(answer)

    _ask_a_person(person)

    assert len(person.asked) == (0 if other_cap else 1)
    assert ("gpt-4o" in chosen.models) == (answer == "allow_once" and not other_cap)
    assert all("limits.max_turn_cost_usd" in json.dumps(question) for question in person.asked)
    if other_cap:
        assert f"limits.max_{other_cap}_cost_usd" in chosen.last_chat["body"]


def test_two_images_at_once_need_one_approval(
    decoy: ModelServer,
    chosen: ModelServer,
    image: Path,  # noqa: F811
) -> None:
    more = "[permissions.ask_before]\nnetwork_egress = false\n"
    more += "[limits]\nmax_turn_cost_usd = 0.001\n" + VISION + _second_provider(chosen)
    configure(chosen, "openai-compatible", "no-vision-model", more=MAY_READ + more)
    _ask_for_tool(chosen, "view_image", times=2, path=str(image))
    person = _Person("allow_once")

    _ask_a_person(person)

    images = [request for request in chosen.requests if request["model"] == "gpt-4o"]
    assert (len(person.asked), len(images)) == (1, 2)


def test_an_image_that_nobody_can_allow_is_refused(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    image: Path,  # noqa: F811
) -> None:
    more = "[permissions.ask_before]\nnetwork_egress = false\n"
    more += "[limits]\nmax_turn_cost_usd = 0.001\n" + VISION + _second_provider(chosen)
    configure(chosen, "openai-compatible", "no-vision-model", more=MAY_READ + more)
    _ask_for_tool(chosen, "view_image", path=str(image))

    boot().chat("What is in it?")

    assert "gpt-4o" not in chosen.models
    assert "limits.max_turn_cost_usd" in chosen.last_chat["body"]


# --- Skill authoring --------------------------------------------------------------------


@pytest.fixture
def runtime(decoy: ModelServer) -> _InProcessGatewayRuntime:
    """The gateway's runtime, with one skill to edit."""
    skill = get_hachi_paths().skills_dir / "greeting.og"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("node hello\n", encoding="utf-8")
    return _InProcessGatewayRuntime()


def test_a_generated_skill_change_counts(
    runtime: _InProcessGatewayRuntime, chosen: ModelServer
) -> None:
    configure(chosen, *PRICED)

    runtime.authoring_generate("greeting.og", "add a line")

    assert _spent_today() == pytest.approx(PRICE_OF_A_CALL)


def test_a_skill_change_is_not_generated_past_the_daily_cap(
    runtime: _InProcessGatewayRuntime, chosen: ModelServer
) -> None:
    configure(chosen, *PRICED, more=DAILY_CAP)
    _spend(1.0)

    with pytest.raises(GatewayUnavailableError, match="limits.max_daily_cost_usd") as refusal:
        runtime.authoring_generate("greeting.og", "add a line")

    assert chosen.requests == []
    assert "API key" not in str(refusal.value)


# --- hachi session retitle --------------------------------------------------------------


def _saved_session(title: str = "") -> str:
    store = SessionStore()
    session_id = store.start_session("gpt-4o")
    store.log_message(session_id, "user", "how do I bake bread at home")
    if title:
        store.set_session_title(session_id, title)
    store.shutdown()
    return session_id


def _title(session_id: str) -> str:
    store = SessionStore()
    session = store.get_session(session_id) or {}
    store.shutdown()
    return str(session.get("title") or "")


def test_a_new_title_counts(decoy: ModelServer, chosen: ModelServer) -> None:
    configure(chosen, *PRICED)
    session_id = _saved_session()

    CliRunner().invoke(app, ["session", "retitle", session_id])

    assert len(chosen.requests) == 1
    assert _spent_today() == pytest.approx(PRICE_OF_A_CALL)


@pytest.mark.parametrize("limit", ["max_session_cost_usd = 1.0", "max_session_tokens = 90000"])
def test_a_session_that_used_up_its_own_cap_still_gets_a_title(
    decoy: ModelServer, chosen: ModelServer, limit: str
) -> None:
    """The caps of a session end with it, and a new title isn't part of the conversation."""
    configure(chosen, *PRICED, more=f"[limits]\n{limit}\n")
    session_id = _saved_session()
    store = SessionStore()
    store.record_session_cost(session_id, 90_000, 1.0)
    store.shutdown()

    result = CliRunner().invoke(app, ["session", "retitle", session_id])

    assert result.exit_code == 0
    assert len(chosen.requests) == 1
    assert _title(session_id) == "A short text"


@pytest.mark.parametrize("title", ["Baking bread", ""])
def test_no_title_is_generated_past_the_daily_cap(
    decoy: ModelServer, chosen: ModelServer, title: str
) -> None:
    """The session keeps its title, or stays untitled so that a later run can name it."""
    configure(chosen, *PRICED, more=DAILY_CAP)
    session_id = _saved_session(title)
    _spend(1.0)

    result = CliRunner().invoke(app, ["session", "retitle", session_id, "--force"])

    assert chosen.requests == []
    assert _title(session_id) == title
    assert result.exit_code == 1
    assert "limits.max_daily_cost_usd" in "".join(result.output.split())
