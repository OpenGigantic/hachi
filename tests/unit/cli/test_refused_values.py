"""A command refuses a value that can't work, and saves nothing then (BB-610)."""

from __future__ import annotations

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import ToolRegistry
from hachi.core.config import OnboardingService, get_hachi_paths, load_saved_settings
from hachi.core.llm import ToolCall
from hachi.core.security import create_default_secret_store
from hachi.jobs.scheduler import Scheduler, ScheduleStore
from hachi.tools.schedule_tools import register_schedule_tools

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

SETTINGS = """\
[provider]
kind = "openai-compatible"
model = "mine"
base_url = "http://127.0.0.1:9/v1"
"""


def _run(*command: str) -> Result:
    result = CliRunner().invoke(app, list(command))
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


def _write_settings() -> bytes:
    settings = get_hachi_paths().global_config_toml
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(SETTINGS, encoding="utf-8")
    return settings.read_bytes()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("provider.model", ""),
        ("provider.model", "  "),
        ("max_tokens", "0"),
        ("max_tokens", "-5"),
        ("provider.base_url", "not a url"),
        ("provider.base_url", "ftp://127.0.0.1/v1"),
        ("provider.base_url", "http://"),
    ],
)
def test_config_set_refuses_a_value_that_cannot_work(key: str, value: str) -> None:
    """BB-610: the command said "Set", and the next chat failed."""
    before = _write_settings()

    result = _run("config-set", "--", key, value)

    assert result.exit_code == 1, result.output
    assert f"Invalid value for {key}" in result.output
    assert get_hachi_paths().global_config_toml.read_bytes() == before


def test_config_set_takes_an_address_as_setup_does() -> None:
    _write_settings()

    assert _run("config-set", "provider.base_url", "127.0.0.1:1234/v1").exit_code == 0

    assert load_saved_settings().provider.base_url == "http://127.0.0.1:1234/v1"


@pytest.mark.parametrize("option", ["--tier", "--permission-tier"])
def test_setup_refuses_a_tier_that_does_not_exist(option: str) -> None:
    """BB-610: one ended in a traceback, and the other was saved as "lightning"."""
    result = _run("setup", option, "bogus")

    assert result.exit_code == 2, result.output
    assert "bogus" in result.output
    assert OnboardingService().resume_state().selected_tier is None


SCHEDULE = ("schedule", "add", "report", "Write it.", "--every", "3600")


@pytest.mark.parametrize(
    "delivery",
    [
        ("--deliver-to", "webhok"),
        ("--deliver-to", "webhook"),
        ("--deliver-to", "webhook", "--webhook-url", "example.com"),
        ("--webhook-url", "https://example.com/hook"),
    ],
    ids=" ".join,
)
def test_a_schedule_whose_result_would_be_lost_is_refused(delivery: tuple[str, ...]) -> None:
    """BB-610: each run did its work, and dropped the result."""
    result = _run(*SCHEDULE, *delivery)

    assert result.exit_code == 2, result.output
    assert "Invalid schedule" in result.output
    assert Scheduler(ScheduleStore(get_hachi_paths().schedules_file)).list_schedules() == []


@pytest.mark.parametrize(
    "delivery",
    [
        (),
        ("--deliver-to", "log"),
        ("--deliver-to", "webhook", "--webhook-url", "https://example.com/hook"),
    ],
    ids=" ".join,
)
def test_a_schedule_with_a_complete_delivery_is_saved(delivery: tuple[str, ...]) -> None:
    assert _run(*SCHEDULE, *delivery).exit_code == 0


def test_a_delivery_in_capitals_is_the_same_delivery() -> None:
    """The command's own delivery compares the saved name exactly."""
    _run(*SCHEDULE, "--deliver-to", "Webhook", "--webhook-url", "https://example.com/hook")

    (saved,) = Scheduler(ScheduleStore(get_hachi_paths().schedules_file)).list_schedules()

    assert saved.deliver_to == "webhook"


def test_the_agent_learns_that_a_webhook_needs_an_address() -> None:
    tools = ToolRegistry()
    scheduler = Scheduler(ScheduleStore(get_hachi_paths().schedules_file))
    register_schedule_tools(tools, scheduler)
    asked = {"name": "report", "task": "Write it.", "kind": "interval", "interval_seconds": 3600}

    answer = tools.execute(
        ToolCall(id="1", name="create_schedule", input={**asked, "deliver_to": "webhook"})
    )

    assert "needs an address" in str(answer)
    assert scheduler.list_schedules() == []


def test_secrets_refuses_two_actions_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-610: --set was ignored, and nothing said so."""
    monkeypatch.setenv("HACHI_SECRET_STORE", "dotenv")
    create_default_secret_store().set("OLD_KEY", "old", metadata={"name": "OLD_KEY"})

    result = _run("secrets", "--set", "NEW_KEY=new", "--delete", "OLD_KEY")

    assert result.exit_code == 2, result.output
    assert create_default_secret_store().get("OLD_KEY") == "old"
    assert not create_default_secret_store().get("NEW_KEY")


@pytest.mark.parametrize("empty", ["OPENAI_API_KEY=", "OPENAI_API_KEY=  "])
def test_set_refuses_an_empty_value(empty: str) -> None:
    """BB-610: the command said "Saved" for a key that wasn't there."""
    result = _run("set", "tavily_api_key=tv-1", empty)

    assert result.exit_code == 1, result.output
    assert "OPENAI_API_KEY" in result.output
    assert "Saved" not in result.output
