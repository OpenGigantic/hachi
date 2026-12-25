"""The Spend page gets the caps that Hachi enforces, wherever they come from."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest

from hachi.core.llm import today_utc_str
from tests.integration.gateway_restarts import CONNECT, run_gateway
from tests.integration.model_server import ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

DAILY = "HACHI_MAX_DAILY_COST_USD"
PER_TASK = "HACHI_MAX_TURN_COST_USD"


def test_a_cap_from_the_environment_is_shown_with_its_variable(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-630: the page said "No cap" while a cap from the environment stopped the chats."""
    configure(chosen, "openai-compatible", "gpt-4o", more="[limits]\nmax_turn_cost_usd = 2.0\n")
    monkeypatch.setenv(DAILY, "0.0001")
    monkeypatch.setenv(PER_TASK, "9")
    monkeypatch.setenv("HACHI_MAX_SESSION_TOKENS", "5000")

    with run_gateway() as gateway:
        limits = gateway.http.get("/config").json()["limits"]
        today = gateway.http.get("/spend/daily").json()
        chat = gateway.open_session()
        gateway.post(chat, "Hello")
        stopped = gateway.post(chat, "Hello again")

    assert "cap" in stopped.text.lower()
    assert (limits["daily_cap_usd"], limits["per_task_cap_usd"]) == (0.0001, 2.0)
    assert (today["daily_cap_usd"], today["task_cap_usd"]) == (0.0001, 2.0)
    assert today["caps"]["max_session_tokens"] == 5000
    assert today["cap_variables"] == {
        "max_daily_cost_usd": DAILY,
        "max_session_tokens": "HACHI_MAX_SESSION_TOKENS",
    }
    assert today["caps_notice"] is None


def test_removing_a_saved_cap_shows_the_one_that_takes_its_place(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(chosen, "openai-compatible", "gpt-4o", more="[limits]\nmax_daily_cost_usd = 50.0\n")
    monkeypatch.setenv(DAILY, "3")

    with run_gateway() as gateway:
        before = gateway.http.get("/spend/daily").json()
        gateway.http.put("/config/limits", json={"daily_cap_usd": 0}).raise_for_status()
        after = gateway.http.get("/spend/daily").json()

    assert (before["daily_cap_usd"], before["cap_variables"]) == (50.0, {})
    assert (after["daily_cap_usd"], after["cap_variables"]) == (3.0, {"max_daily_cost_usd": DAILY})


def test_a_variable_that_cannot_be_a_cap_is_named_and_the_settings_still_load(
    chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(chosen, "openai-compatible", "gpt-4o")
    monkeypatch.setenv(DAILY, "five")

    with run_gateway() as gateway:
        config = gateway.http.get("/config")
        today = gateway.http.get("/spend/daily")
        chat = gateway.http.post("/sessions", json=CONNECT)

    assert (config.status_code, today.status_code) == (200, 200)
    assert DAILY in today.json()["caps_notice"]
    assert chat.status_code >= 400, "a conversation starts without the cap"
    # BB-779: the chat said only "Internal server error".
    assert chat.json()["code"] == "invalid_settings"
    assert chat.json()["message"] == (
        f"The environment variable {DAILY} must be a finite number, 0 or more (0 means no cap). "
        "No conversation can start until you correct it and restart Hachi."
    )


@pytest.fixture
def another_date() -> Iterator[None]:
    """Move this computer to a time zone where today's date isn't the UTC date."""
    if not hasattr(time, "tzset"):
        pytest.skip("Windows can't change the time zone of one process")
    # 14 hours ahead of UTC, or 11 behind it. Etc/GMT names have the opposite sign.
    zone = "Etc/GMT-14" if datetime.now(UTC).hour >= 11 else "Etc/GMT+11"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", zone)
        time.tzset()
        yield
    time.tzset()


@pytest.mark.usefixtures("another_date")
def test_the_day_of_the_page_is_the_day_that_the_cap_counts(chosen: ModelServer) -> None:
    """BB-675: the page showed $0 while the cap already refused every call."""
    configure(chosen, "openai-compatible", "gpt-4o")

    with run_gateway() as gateway:
        gateway.post(gateway.open_session(), "Hello")
        today = gateway.http.get("/spend/daily").json()
        overview = gateway.http.get("/spend").json()

    assert date.today().isoformat() != today_utc_str()
    assert today["date"] == today_utc_str()
    assert today["spent_usd"] > 0
    assert overview["cumulative_usd"] == pytest.approx(today["spent_usd"])
