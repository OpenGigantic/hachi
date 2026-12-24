"""No text goes to a model while the settings file can't be read.

Hachi doesn't know the chosen provider or the spending caps then. Its defaults name another
company, and the key of that company may be in the environment.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hachi.channels.base import InboundMessage
from hachi.channels.router import ChannelRouter
from hachi.channels.runner import GatewaySessionRunner
from hachi.cli.gateway_server import _gateway_readiness_probe
from hachi.cli.main import app
from hachi.core.agent import ToolRegistry
from hachi.core.config import SettingsFileError, get_hachi_paths
from hachi.core.llm import ToolCall
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.jobs.scheduler import Scheduler, ScheduleStore
from hachi.tools.voice_tools import register_voice_tools
from tests.integration.gateway_restarts import CONNECT, run_gateway
from tests.integration.model_server import EXCHANGE, OWN_KEY, ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

# The [agent table is never closed, in line 11 of the file that configure() writes.
TYPO = "[limits]\nmax_session_cost_usd = 5.0\n[agent\nmax_tokens = 4096\n"


def _break_settings(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "mine", more=TYPO)


def _names_the_line(text: str) -> bool:
    words = " ".join(text.split())
    return "settings.toml" in words and "line 11" in words and "hachi config-validate" in words


def _save_schedule() -> str:
    scheduler = Scheduler(ScheduleStore(get_hachi_paths().schedules_file))
    return scheduler.add(
        name="report", task="Write it.", kind="interval", interval_seconds=60
    ).schedule_id


def _save_session_without_title() -> None:
    store = SessionStore()
    session_id = store.start_session(model="mine")
    store.log_message(session_id, "user", "Please plan my private trip")
    store.flush_sync()
    store.shutdown()


@pytest.mark.parametrize(
    "command",
    [("run", "Hello"), ("run", "--repl"), ("run",), ("schedule", "run-now", "report")],
    ids=" ".join,
)
def test_no_command_starts_a_chat(
    decoy: ModelServer, chosen: ModelServer, command: tuple[str, ...]
) -> None:
    """BB-605: a typo in another section sent the chat to another company, without a cap."""
    _save_schedule()
    _break_settings(chosen)

    result = CliRunner().invoke(app, list(command), input="Hello\nexit\n")

    assert result.exit_code == 1
    assert _names_the_line(result.output), result.output
    assert chosen.requests == decoy.requests == []


def test_titles_are_not_made_on_the_defaults(decoy: ModelServer, chosen: ModelServer) -> None:
    """BB-605: ``hachi session retitle`` sent the first message to another company."""
    _save_session_without_title()
    _break_settings(chosen)

    result = CliRunner().invoke(app, ["session", "retitle"])

    assert result.exit_code == 1
    assert _names_the_line(result.output), result.output
    assert decoy.requests == []


def test_the_gateway_opens_no_session_and_keeps_the_open_ones(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    """BB-605: a new chat in a running gateway used another company's model."""
    configure(chosen, "openai-compatible", "mine")
    with run_gateway() as gateway:
        open_session = gateway.open_session()
        _break_settings(chosen)

        refused = gateway.http.post("/sessions", json=CONNECT)
        gateway.say(open_session, "Hello")
        ready, blockers, _checks = _gateway_readiness_probe()

    assert (refused.status_code, refused.json()["code"]) == (500, "invalid_settings")
    assert _names_the_line(refused.json()["message"])
    assert set(chosen.chats) == {("mine", OWN_KEY)}
    assert decoy.requests == []
    assert (ready, "provider_configured" in blockers) == (False, True)


def test_a_web_save_says_what_is_wrong_with_the_file(chosen: ModelServer) -> None:
    configure(chosen, "openai-compatible", "mine")
    with run_gateway() as gateway:
        _break_settings(chosen)
        broken = get_hachi_paths().global_config_toml.read_bytes()

        answer = gateway.http.put("/config/limits", json={"daily_cap_usd": 5})

    assert answer.json()["code"] == "invalid_settings"
    assert "settings.toml" in answer.json()["message"]
    assert "line 11" in answer.json()["message"]
    assert get_hachi_paths().global_config_toml.read_bytes() == broken


def test_a_skill_change_is_not_written_by_another_model(
    decoy: ModelServer, chosen: ModelServer
) -> None:
    """BB-605: the web UI's skill editor sent the skill to another company."""
    configure(chosen, "openai-compatible", "mine")
    with run_gateway() as gateway:
        gateway.open_session()
        name = gateway.http.get("/authoring/targets").json()[0]["name"]
        _break_settings(chosen)

        answer = gateway.http.post(
            f"/authoring/targets/{name}/generate", json={"prompt": "Say it shorter."}
        )

    assert answer.json()["code"] == "invalid_settings"
    assert decoy.requests == []


def test_a_message_from_a_channel_gets_the_reason(decoy: ModelServer, chosen: ModelServer) -> None:
    _break_settings(chosen)
    runner = GatewaySessionRunner()
    router = ChannelRouter(runner, allowlist=["7"])

    reply = router.dispatch(InboundMessage("telegram", "7", "Hello"))

    assert _names_the_line(reply.text)
    assert decoy.requests == []


def test_facts_are_not_read_by_another_model(decoy: ModelServer, chosen: ModelServer) -> None:
    """BB-605: a job without a recorded provider sent the conversation to the default one."""
    _break_settings(chosen)

    assert handle_extract_fact(session_id="s1", text=EXCHANGE) == "skipped:no_llm_client"
    assert decoy.requests == []


def test_speech_is_not_sent(
    decoy: ModelServer, chosen: ModelServer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The environment can name a speech server, but the daily cap is in the broken file."""
    for direction in ("STT", "TTS"):
        monkeypatch.setenv(f"HACHI_{direction}_BASE_URL", f"{decoy.url}/v1")
        monkeypatch.setenv(f"HACHI_{direction}_API_KEY", "speech-key")
    recording = tmp_path / "note.wav"
    recording.write_bytes(b"RIFF" + bytes(3_000))
    tools = ToolRegistry()
    register_voice_tools(tools)
    spoken = {"text": "my private text", "path": str(tmp_path / "reply.mp3")}
    configure(chosen, "openai-compatible", "mine")
    with run_gateway() as gateway:
        _break_settings(chosen)

        answers = [
            gateway.http.post("/voice/transcribe", files={"audio": recording.open("rb")}),
            gateway.http.post("/voice/speak", json={"text": "my private text"}),
        ]
        said = [
            tools.execute(ToolCall(id="1", name="speak_text", input=spoken)),
            tools.execute(
                ToolCall(id="2", name="transcribe_audio", input={"path": str(recording)})
            ),
        ]

    assert decoy.requests == []
    assert [answer.json()["code"] for answer in answers] == ["invalid_settings"] * 2
    assert all(_names_the_line(text) for text in map(str, said))


def test_a_schedule_that_was_due_once_stays_due(decoy: ModelServer, chosen: ModelServer) -> None:
    """The task isn't lost: it runs once the file is repaired."""
    scheduler = Scheduler(ScheduleStore(get_hachi_paths().schedules_file))
    past = datetime.now(UTC) - timedelta(seconds=5)
    scheduler.add(name="report", task="Write it.", kind="once", run_at=past.isoformat())
    _break_settings(chosen)

    result = CliRunner().invoke(app, ["schedule", "run-due"])

    assert _names_the_line(result.output)
    assert [schedule.name for schedule in scheduler.due()] == ["report"]
    assert decoy.requests == []


@pytest.mark.parametrize(
    "command",
    [("setup",), ("setup", "--permission-tier", "sandbox"), ("quickstart", "--yes")],
    ids=" ".join,
)
def test_setup_says_what_is_wrong_and_changes_nothing(
    chosen: ModelServer, command: tuple[str, ...]
) -> None:
    """BB-605: ``hachi setup`` ended in a traceback."""
    _break_settings(chosen)
    broken = get_hachi_paths().global_config_toml.read_bytes()

    result = CliRunner().invoke(app, list(command))

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "line 11" in " ".join(result.output.split())
    assert get_hachi_paths().global_config_toml.read_bytes() == broken


def test_a_session_starts_again_once_the_file_is_repaired(
    chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    _break_settings(chosen)
    with pytest.raises(SettingsFileError):
        boot_agent()

    configure(chosen, "openai-compatible", "mine")
    boot().chat("Hello")

    assert chosen.chats == [("mine", OWN_KEY)]
