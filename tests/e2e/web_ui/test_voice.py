"""Speaking and listening. No test uses a microphone, makes a sound, or asks a real service."""

from __future__ import annotations

import json
import re
import threading
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import (
    button,
    expect_toast,
    message_box,
    open_page,
    reply_with,
    send,
    start_chat,
    wait_for_reply,
)
from tests.e2e.web_ui.served import Answer, serve
from tests.e2e.web_ui.speech_server import KEY, SpeechServer, running_speech_server

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Browser, Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi

# A tone in place of a microphone. The page records it as it would record a person.
TONE = """
Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia: async () => {
  const audio = new AudioContext();
  await audio.resume();
  const tone = audio.createOscillator();
  const volume = audio.createGain();
  const speaker = audio.createMediaStreamDestination();
  tone.connect(volume).connect(speaker);
  tone.start();
  // It is heard for a second, and then there is silence.
  volume.gain.setValueAtTime(0, audio.currentTime + 1);
  window.hush = () => tone.stop();
  return speaker.stream;
} } });
"""
NO_MICROPHONE = """
Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia: async () => {
  throw new DOMException('denied', 'NotAllowedError');
} } });
"""
# WebKit on Linux has no MediaRecorder. Count whether a microphone is asked for.
NO_RECORDER = """
delete window.MediaRecorder;
if (typeof MediaRecorder !== 'undefined') {
  Object.defineProperty(window, 'MediaRecorder', { value: undefined });
}
window.askedForMicrophone = 0;
Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia: async () => {
  window.askedForMicrophone += 1;
  throw new DOMException('denied', 'NotAllowedError');
} } });
"""
# The gateway transcribes only where the browser has no speech recognition of its own.
NO_RECOGNITION = """
for (const name of ['SpeechRecognition', 'webkitSpeechRecognition']) {
  Object.defineProperty(window, name, { value: undefined });
}
"""
# The one in the browser would send what it hears to its maker.
RECOGNITION = """
class Recognition {
  start() {
    const heard = [{ transcript: 'buy oat milk' }];
    heard.isFinal = true;
    setTimeout(() => this.onresult({ resultIndex: 0, results: [heard] }), 50);
  }
  stop() { setTimeout(() => this.onend()); }
  abort() { this.onend(); }
}
for (const name of ['SpeechRecognition', 'webkitSpeechRecognition']) {
  Object.defineProperty(window, name, { value: Recognition });
}
"""
# Keeps what the page reads aloud, which ends only when the page says so.
QUIET_VOICE = """
window.spoken = [];
window.isSpeaking = false;
Object.defineProperty(window, 'speechSynthesis', { value: {
  speak: (utterance) => { window.spoken.push(utterance.text); window.isSpeaking = true; },
  cancel: () => { window.isSpeaking = false; },
} });
"""


@pytest.fixture(scope="module")
def speech(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SpeechServer]:
    with running_speech_server(tmp_path_factory.mktemp("speech")) as server:
        yield server


@pytest.fixture(scope="module")
def web_ui(
    browsers: dict[str, Browser], speech: SpeechServer, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[ServedWebUi]:
    """Serve the web UI with a server for speech, which also gets each call to the outside."""
    home = tmp_path_factory.mktemp("home")
    with serve(home, variables=speech.variables) as served:
        yield served
        assert served.calls_outside() == []
    assert [request.path for request in speech.requests if request.path[-4:] == ":443"] == []


@pytest.fixture(autouse=True)
def _start_with_the_first_settings(web_ui: ServedWebUi, speech: SpeechServer) -> Iterator[None]:
    speech.requests.clear()
    yield
    names = ("tts_provider", "tts_voice", "elevenlabs_api_key_env", "elevenlabs_voice_id")
    cleared = {**dict.fromkeys(names), "tts_provider": "openai"}
    with web_ui.api() as api:
        api.put("/voice/config", json=cleared).raise_for_status()


def open_voice_settings(page: Page, web_ui: ServedWebUi) -> None:
    open_page(page, web_ui, "/settings")
    sections = page.get_by_role("navigation", name="Settings sections")
    sections.get_by_role("link", name="Voice", exact=True).click()
    expect(page.get_by_text("Voice is ready")).to_be_visible()


def expect_to_play(page: Page, name: str) -> None:
    """Press a button that plays a voice, and wait until the voice has ended."""
    button(page, name).click()
    expect(button(page, "Playing…")).to_be_visible()
    expect(button(page, name)).to_be_visible()
    expect(page.get_by_text(re.compile("^Could not play"))).to_have_count(0)


def pick_voice(page: Page, name: str) -> None:
    button(page, "Talk to Hachi").click()
    page.get_by_role("menuitem", name=re.compile(name)).click()


def skip_without_recorder(page: Page) -> None:
    """Skip when the engine has no MediaRecorder, as WebKit on Linux does not."""
    if not page.evaluate("typeof MediaRecorder !== 'undefined'"):
        pytest.skip("this engine has no MediaRecorder")


def hold(control: Locator, page: Page, milliseconds: int = 700) -> None:
    """Hold the button as long as a person says something, which the recording needs."""
    control.hover()
    page.mouse.down()
    expect(button(page, "Release to send")).to_be_visible()
    page.wait_for_timeout(milliseconds)
    page.mouse.up()


def test_the_test_button_plays_the_chosen_voice(
    page: Page, web_ui: ServedWebUi, speech: SpeechServer
) -> None:
    open_voice_settings(page, web_ui)

    expect_to_play(page, "Test voice")

    [request] = speech.requests
    assert (request.path, request.key) == ("/v1/audio/speech", KEY)
    assert json.loads(request.body)["voice"] == "alloy"


def test_a_click_on_a_voice_plays_it_and_saving_keeps_it(
    page: Page, web_ui: ServedWebUi, speech: SpeechServer
) -> None:
    open_voice_settings(page, web_ui)
    nova = button(page, "nova")

    with page.expect_response("**/api/voice/speak"):
        nova.click()
    expect(nova).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_text(re.compile("^Could not play"))).to_have_count(0)
    assert [json.loads(request.body)["voice"] for request in speech.requests] == ["nova"]
    assert web_ui.read("/voice/config")["tts_voice"] == "alloy"

    button(page, "Save voice settings").click()
    expect(page.get_by_text("Saved", exact=True)).to_be_visible()
    assert web_ui.read("/voice/config")["tts_voice"] == "nova"


def test_the_fields_of_elevenlabs_are_stored_and_its_voice_is_played(
    page: Page, web_ui: ServedWebUi, speech: SpeechServer
) -> None:
    open_voice_settings(page, web_ui)
    button(page, "elevenlabs").click()
    page.get_by_label("ElevenLabs voice ID").fill("voice-of-the-test")
    page.get_by_role("button", name=re.compile("^Advanced")).click()
    page.get_by_label("ElevenLabs API key env var").fill("CHOSEN_KEY")
    button(page, "Save voice settings").click()

    expect(page.get_by_text("Saved", exact=True)).to_be_visible()
    stored = web_ui.read("/voice/config")
    assert stored["tts_provider"] == "elevenlabs"
    assert stored["elevenlabs_voice_id"] == "voice-of-the-test"
    assert stored["elevenlabs_api_key_env"] == "CHOSEN_KEY"
    expect(page.get_by_text("Hachi speaks with voice-of-the-test")).to_be_visible()

    expect_to_play(page, "Test voice")
    page.get_by_label("ElevenLabs voice ID").fill("another-voice")
    expect_to_play(page, "Preview voice")

    # The key is the one in the variable that the settings name.
    asked = [(request.path, request.key) for request in speech.requests]
    assert asked == [
        ("/v1/text-to-speech/voice-of-the-test", "a-key"),
        ("/v1/text-to-speech/another-voice", "a-key"),
    ]
    page.reload()
    expect(page.get_by_label("ElevenLabs voice ID")).to_have_value("voice-of-the-test")


def test_a_key_in_place_of_its_variable_is_refused(page: Page, web_ui: ServedWebUi) -> None:
    open_voice_settings(page, web_ui)
    button(page, "elevenlabs").click()
    page.get_by_role("button", name=re.compile("^Advanced")).click()
    page.get_by_label("ElevenLabs API key env var").fill("sk-0123-secret")

    button(page, "Save voice settings").click()

    expect(page.get_by_text("must be the name of an environment variable")).to_be_visible()
    assert web_ui.read("/voice/config")["elevenlabs_api_key_env"] is None
    assert "sk-0123-secret" not in (web_ui.home / ".config/hachi/settings.toml").read_text("utf-8")


def test_what_you_say_while_you_hold_the_button_is_sent(
    page: Page, web_ui: ServedWebUi, speech: SpeechServer
) -> None:
    skip_without_recorder(page)
    page.add_init_script(TONE + NO_RECOGNITION)
    start_chat(page, web_ui)
    web_ui.answers[:] = [Answer("Oat milk.")]
    pick_voice(page, "Push to talk")

    hold(button(page, "Hold to talk"), page)

    expect(reply_with(page, "Oat milk.")).to_be_visible()
    assert speech.heard in web_ui.model.last_chat["body"]
    [request] = speech.requests
    assert request.path == "/v1/audio/transcriptions"
    # What it records is what its name says, in each engine.
    assert re.search(rb'filename="[^"]+\.webm"', request.body)
    assert b"\x1aE\xdf\xa3" in request.body
    expect(message_box(page)).to_be_visible()


def test_dictation_ends_up_in_the_message_and_waits_there(
    page: Page, web_ui: ServedWebUi, speech: SpeechServer
) -> None:
    skip_without_recorder(page)
    page.add_init_script(TONE + NO_RECOGNITION)
    start_chat(page, web_ui)
    message_box(page).fill("Tell me:")

    pick_voice(page, "Dictate")
    expect(page.get_by_text("Dictating…")).to_be_visible()
    page.wait_for_timeout(700)
    button(page, "Stop dictation").click()

    expect(message_box(page)).to_have_value(f"Tell me: {speech.heard}")
    expect(button(page, "Send message")).to_be_enabled()


@pytest.mark.parametrize("way", ["Dictate", "Push to talk"])
def test_the_recognition_of_the_browser_comes_first(
    page: Page, web_ui: ServedWebUi, speech: SpeechServer, way: str
) -> None:
    page.add_init_script(RECOGNITION)
    start_chat(page, web_ui)
    web_ui.answers[:] = [Answer("It is on the list.")]

    pick_voice(page, way)
    if way == "Dictate":
        expect(message_box(page)).to_have_value("buy oat milk")
        button(page, "Stop dictation").click()
        button(page, "Send message").click()
    else:
        hold(button(page, "Hold to talk"), page, 200)

    expect(reply_with(page, "It is on the list.")).to_be_visible()
    assert "buy oat milk" in web_ui.model.last_chat["body"]
    assert speech.requests == []


def test_leaving_the_voice_row_sends_nothing(
    page: Page, web_ui: ServedWebUi, speech: SpeechServer
) -> None:
    start_chat(page, web_ui)
    message_box(page).fill("half a sentence")
    pick_voice(page, "Push to talk")

    button(page, "Leave voice").click()

    expect(message_box(page)).to_have_value("half a sentence")
    assert speech.requests == []


def test_a_microphone_that_is_not_allowed_says_so(page: Page, web_ui: ServedWebUi) -> None:
    skip_without_recorder(page)
    page.add_init_script(NO_MICROPHONE + NO_RECOGNITION)
    start_chat(page, web_ui)

    pick_voice(page, "Dictate")

    expect_toast(page, "Microphone access denied")
    expect(button(page, "Talk to Hachi")).to_be_visible()


def test_a_browser_that_cannot_record_says_so_before_asking(
    page: Page, web_ui: ServedWebUi
) -> None:
    """BB-1519: voice input says the browser can't record instead of blaming the microphone."""
    page.add_init_script(NO_RECORDER + NO_RECOGNITION)
    start_chat(page, web_ui)

    pick_voice(page, "Dictate")
    expect_toast(page, "This browser can't record sound")
    expect(page.get_by_text("Microphone access denied")).to_have_count(0)
    assert page.evaluate("window.askedForMicrophone") == 0

    pick_voice(page, "Push to talk")
    control = button(page, "Hold to talk")
    control.hover()
    page.mouse.down()
    expect(page.get_by_role("button", name="Release to send")).to_have_count(0)
    page.mouse.up()
    assert page.evaluate("window.askedForMicrophone") == 0
    button(page, "Leave voice").click()

    pick_voice(page, "Continuous")
    talk = page.get_by_role("dialog", name="Continuous voice")
    expect(talk.get_by_text("This browser can't record sound")).to_be_visible()
    assert page.evaluate("window.askedForMicrophone") == 0
    button(talk, "End voice").click()
    expect(talk).to_have_count(0)


def test_a_hands_free_conversation_hears_answers_and_ends(
    page: Page, web_ui: ServedWebUi, speech: SpeechServer
) -> None:
    """BB-1485: in WebKit it never sent what it heard."""
    skip_without_recorder(page)
    page.add_init_script(TONE + NO_RECOGNITION)
    start_chat(page, web_ui)
    end = threading.Event()
    web_ui.answers[:] = [Answer("Oat milk is on it.", end=end)]

    pick_voice(page, "Continuous")
    talk = page.get_by_role("dialog", name="Continuous voice")
    expect(talk.get_by_text("Hachi is thinking…")).to_be_visible()
    expect(talk.get_by_text(speech.heard)).to_be_visible()
    # A slow computer can hear a pause in the tone, and then the rest of it as a second sentence.
    page.evaluate("window.hush()")
    end.set()
    # It listens again after the answer. Without a real microphone, WebKit refuses to play a
    # sound that no click asked for, so only what the gateway got says that it was spoken.
    expect(talk.get_by_text("Listening…")).to_be_visible(timeout=15_000)
    button(talk, "Mute").click()
    expect(talk.get_by_text("Muted")).to_be_visible()
    button(talk, "Resume listening").click()
    expect(talk.get_by_text("Listening…")).to_be_visible()
    button(talk, "End voice").click()

    expect(talk).to_have_count(0)
    heard, said = speech.requests
    assert heard.path == "/v1/audio/transcriptions"
    assert json.loads(said.body)["input"].startswith("Oat milk is on it.")
    assert speech.heard in web_ui.model.last_chat["body"]


def test_a_reply_is_read_aloud_until_you_stop_it(page: Page, web_ui: ServedWebUi) -> None:
    page.add_init_script(QUIET_VOICE)
    start_chat(page, web_ui)
    send(page, web_ui, "Hello", Answer("This is **bold**, and `code`."))
    wait_for_reply(page)

    button(page, "Read aloud").click()
    expect(button(page, "Stop speaking")).to_be_visible()
    assert page.evaluate("window.spoken") == ["This is bold, and code."]
    button(page, "Stop speaking").click()

    expect(button(page, "Read aloud")).to_be_visible()
    assert page.evaluate("window.isSpeaking") is False
