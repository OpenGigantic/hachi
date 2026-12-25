"""Tests for what the cockpit says about today's spend and the spend caps."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widgets import Static

from hachi.client.gateway import GatewayClient
from hachi.tui.cockpit.composer import Composer
from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.trust_bar import TrustBar
from hachi.tui.cockpit.views.chat import ChatView
from hachi.tui.cockpit.views.governance import GovernanceView
from hachi.tui.cockpit.views.tasks import TasksView

_LiveData = Callable[..., CockpitData]

_NO_CAPS = {"per_task_cap_usd": None, "daily_cap_usd": None}
_ALL_CAPS = {"per_task_cap_usd": 0.75, "daily_cap_usd": 2.5, "max_turn_tokens": 32000}
# One session cost $0.05, and every session today cost $0.12 together.
_SPEND_TODAY = {"models": [{"name": "m", "tokens": 10, "cost": 0.05}], "cumulative_usd": 0.12}


@pytest.fixture
def live_data(monkeypatch: pytest.MonkeyPatch) -> Iterator[_LiveData]:
    """Return a builder of CockpitData whose gateway answers with the given limits and spend."""
    real_client = httpx.Client

    def _build(limits: dict[str, Any], spend: dict[str, Any], *, is_up: bool = True) -> CockpitData:
        responses: dict[str, Any] = {
            "/config": {"permissions": {"tier": "guided"}, "limits": limits},
            "/spend": spend,
            "/jobs/active": [{"job_id": "j1", "kind": "embed", "status": "running"}],
        }

        def _handle(request: httpx.Request) -> httpx.Response:
            if not is_up:
                return httpx.Response(503, json={}, request=request)
            return httpx.Response(200, json=responses.get(request.url.path, []), request=request)

        def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
            kwargs["transport"] = httpx.MockTransport(_handle)
            return real_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "Client", _fake_client)
        return CockpitData(GatewayClient("http://gateway.test"))

    yield _build


class _CockpitParts(App[None]):
    """A host for the widgets that show spend."""

    def compose(self) -> ComposeResult:
        """Yield the trust bar, the governance view, and the tasks view."""
        yield TrustBar()
        yield GovernanceView()
        yield TasksView()


def _read(show: Callable[[Pilot[None]], str]) -> str:
    """Mount the widgets, run *show* on them, and return the text it reads."""

    async def _body() -> str:
        async with _CockpitParts().run_test(headless=True, size=(160, 60)) as pilot:
            text = show(pilot)
            await pilot.pause()
            return text

    return asyncio.run(_body())


def _trust_bar_text(data: CockpitData) -> str:
    def _show(pilot: Pilot[None]) -> str:
        bar = pilot.app.query_one(TrustBar)
        bar.set_snapshot(data.trust_bar())
        return str(bar.query_one("#tb-text", Static).render())

    return _read(_show)


def _budgets_text(data: CockpitData) -> str:
    def _show(pilot: Pilot[None]) -> str:
        view = pilot.app.query_one(GovernanceView)
        view.populate(data)
        view.move_selection(1)
        return str(view.query_one("#gov-pane", Static).render())

    return _read(_show)


def _row(text: str, label: str) -> str:
    return next(line for line in text.splitlines() if label in line).split(label)[1].strip()


def test_the_trust_bar_measures_todays_spend_against_the_daily_cap(live_data: _LiveData) -> None:
    """BB-1349: the bar shows the saved cap, and compares it with the whole day's spend."""
    text = _trust_bar_text(live_data(_ALL_CAPS, {**_SPEND_TODAY, "cumulative_usd": 1.5}))
    assert "$1.50 / $2.50 today  ▓▓▓░░" in text


@pytest.mark.parametrize(
    ("spend", "amount"),
    [(_SPEND_TODAY, "$0.12"), ({"turns": [], "tidies": [], "models": []}, "$0.00")],
    ids=["spent-today", "nothing-spent-today"],
)
def test_the_trust_bar_says_when_there_is_no_daily_cap(
    live_data: _LiveData, spend: dict[str, Any], amount: str
) -> None:
    """BB-1349: without a cap there is no limit to show, and no bar that implies one."""
    text = _trust_bar_text(live_data(_NO_CAPS, spend))
    assert "$5.00" not in text
    assert "░" not in text
    assert f"{amount} today, no daily cap" in text


def test_the_trust_bar_shows_no_amounts_it_could_not_load(live_data: _LiveData) -> None:
    """BB-1349: a gateway that doesn't answer leaves the spend unknown."""
    text = _trust_bar_text(live_data(_ALL_CAPS, _SPEND_TODAY, is_up=False))
    assert "$" not in text
    assert "░" not in text
    assert "today's spend: not loaded" in text


@pytest.mark.parametrize(
    ("limits", "is_up", "rows"),
    [
        (_ALL_CAPS, True, ("$2.50", "$0.75", "32 000")),
        (_NO_CAPS, True, ("no cap", "no cap", "no cap")),
        (_ALL_CAPS, False, ("not loaded", "not loaded", "not loaded")),
    ],
    ids=["caps-set", "no-caps", "gateway-down"],
)
def test_the_budgets_pane_shows_the_saved_caps(
    live_data: _LiveData, limits: dict[str, Any], is_up: bool, rows: tuple[str, str, str]
) -> None:
    """BB-1349: the pane printed $5.00, $1.00, and 32 000 whatever the settings said."""
    text = _budgets_text(live_data(limits, _SPEND_TODAY, is_up=is_up))
    labels = ("daily spend cap", "per-task cap", "token cap / turn")
    assert tuple(_row(text, label) for label in labels) == rows


def test_a_background_task_shows_no_budget(live_data: _LiveData) -> None:
    """BB-1349: the gateway reports no budget for a job, so its details don't show one."""
    data = live_data(_NO_CAPS, _SPEND_TODAY)

    def _show(pilot: Pilot[None]) -> str:
        view = pilot.app.query_one(TasksView)
        view.populate(data)
        return "\n".join(str(static.render()) for static in view.query(Static))

    text = _read(_show)
    assert "embed" in text
    assert "budget" not in text


_UNENFORCED = (
    "Your daily spending cap can't stop this model, because Hachi has no price for "
    "[free]/model-x and counts its cost as $0."
)


def _sse(*events: tuple[str, dict[str, Any]]) -> bytes:
    """Encode runtime events the way the gateway streams them."""
    frames = [
        f"id: {n}\ndata: {json.dumps({'sequence': n, 'event_type': kind, 'payload': payload})}\n\n"
        for n, (kind, payload) in enumerate(events, start=1)
    ]
    return "".join(frames).encode()


def _chat_transcript(monkeypatch: pytest.MonkeyPatch, stream: bytes) -> str:
    """Send one prompt to a gateway that streams *stream*, and return the finished transcript."""
    real_client = httpx.Client

    def _handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/stream"):
            return httpx.Response(200, content=stream, request=request)
        return httpx.Response(200, json={"session_id": "s1", "response": ""}, request=request)

    def _fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(_handle)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _fake_client)

    async def _body() -> str:
        async with _ChatHost().run_test(headless=True, size=(160, 60)) as pilot:
            chat = pilot.app.query_one(ChatView)
            chat.populate(CockpitData(GatewayClient("http://gateway.test")))
            composer = chat.query_one(Composer)
            composer.focus()
            composer.value = "hello"
            await pilot.press("enter")
            transcript = ""
            async with asyncio.timeout(30):
                # The reply line ends with a caret until its stream completes.
                while "you ▸" not in transcript or "hachi ▸" not in transcript or "█" in transcript:
                    await pilot.pause(0.01)
                    transcript = str(chat.query_one("#chat-transcript", Static).render())
            return transcript

    return asyncio.run(_body())


class _ChatHost(App[None]):
    """A host for the chat view."""

    def compose(self) -> ComposeResult:
        """Yield the chat view."""
        yield ChatView()


def test_the_chat_warns_when_a_cap_cannot_stop_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """The warning is shown in full, and the reply goes on after it."""
    transcript = _chat_transcript(
        monkeypatch,
        _sse(
            ("text.stream.delta", {"text": "Here is "}),
            ("budget.unenforced", {"message": _UNENFORCED}),
            ("text.stream.delta", {"text": "the answer."}),
            ("session.chat.completed", {}),
        ),
    )
    assert f"⚠ {_UNENFORCED}" in transcript
    assert "hachi ▸ Here is the answer.\n" in transcript


def test_the_chat_shows_no_empty_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """An event without a message has nothing to tell the user."""
    transcript = _chat_transcript(
        monkeypatch,
        _sse(
            ("budget.unenforced", {}),
            ("text.stream.delta", {"text": "Done."}),
            ("session.chat.completed", {}),
        ),
    )
    assert "⚠" not in transcript
    assert "hachi ▸ Done.\n" in transcript
