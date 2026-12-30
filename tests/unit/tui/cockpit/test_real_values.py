"""BB-440: with a gateway, the cockpit shows what the gateway reports, or nothing."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from textual.widgets import Static

from hachi.tui.cockpit.app import CockpitApp
from hachi.tui.cockpit.nav import VIEWS
from hachi.tui.cockpit.screen import CockpitScreen
from hachi.tui.cockpit.views.chat import ChatView

_SPEND = {
    "turns": [{"n": 1, "inT": 0, "out": 5000, "cost": 0.02}] * 2,
    "models": [
        {
            "name": "model-x",
            "tokens": 10000,
            "input_tokens": 9000,
            "output_tokens": 1000,
            "cost": 0.04,
        }
    ],
    "cumulative_usd": 0.07,
}
_FACTS = {"id": "user_profile", "title": "About you", "facts": [{"id": "f1", "text": "Likes tea"}]}
_AUDIT = [
    {"operation": "read", "tool": "read_file", "target": "old.txt", "decision": "approve"},
    {"operation": "write", "tool": "write_file", "target": "new.txt", "decision": "deny"},
]
_NEW_HOME: dict[str, Any] = {
    "/config": {
        "provider": {"kind": "openai-compatible", "model": "model-x"},
        "permissions": {"tier": "sandbox"},
        "limits": {"daily_cap_usd": None},
    },
    "/spend": {"turns": [], "models": [], "cumulative_usd": 0.0},
    "/approvals": {"pending": []},
    "/memory": {"groups": [], "blocked": []},
}

# Values of the sample data and of the design, which no gateway in these tests reports.
_INVENTED = (
    "claude",
    "AI funding",
    "1,284",
    "218",
    "5 / turn",
    "Hachi is working",
    "researcher",
    "job-001",
    "Summarize project notes",
    "write_file",
    "Daily digest",
    "JetBrains",
    "signing",
    "61%",
    "sonnet",
    "sample data",
)

Answers = dict[str, Any]
Connect = Callable[[Answers | None], CockpitApp]


@pytest.fixture
def connect(monkeypatch: pytest.MonkeyPatch) -> Iterator[Connect]:
    """Return a function that opens the cockpit on a gateway with the given answers."""
    real_client = httpx.Client

    def _connect(answers: Answers | None) -> CockpitApp:
        def _answer(request: httpx.Request) -> httpx.Response:
            if answers is None:
                return httpx.Response(503, json={}, request=request)
            return httpx.Response(200, json=answers.get(request.url.path, []), request=request)

        def _client(*args: Any, **kwargs: Any) -> httpx.Client:
            return real_client(*args, **kwargs, transport=httpx.MockTransport(_answer))

        monkeypatch.setattr(httpx, "Client", _client)
        return CockpitApp("http://gateway.test")

    yield _connect


def _read(app: CockpitApp, *views: str) -> dict[str, str]:
    """Return the text of each of *views*, with every section of it, and of the top bar."""

    async def _main() -> dict[str, str]:
        texts: dict[str, str] = {}
        async with app.run_test(size=(200, 70)) as pilot:
            screen = pilot.app.screen
            assert isinstance(screen, CockpitScreen)
            for view in views:
                screen.go(view)
                pane = screen.query_one(f"#view-{view}")
                shown: list[str] = []
                for _ in range(8):
                    await pilot.pause()
                    shown += [str(static.render()) for static in pane.query(Static)]
                    if hasattr(pane, "move_selection"):
                        pane.move_selection(1)
                texts[view] = "\n".join(shown)
            texts["bar"] = str(screen.query_one("#tb-text", Static).render())
        return texts

    return asyncio.run(_main())


def _row(text: str, label: str) -> str:
    return next(line for line in text.splitlines() if line.strip().startswith(label))


@pytest.mark.parametrize("answers", [_NEW_HOME, None], ids=["new home", "no answer"])
def test_no_view_shows_values_that_the_gateway_did_not_report(
    connect: Connect, answers: Answers | None
) -> None:
    # The skills view still shows sample skills when the gateway fails: see BB-440.
    views = [v.view_id for v in VIEWS if answers is not None or v.view_id != "skills"]
    texts = _read(connect(answers), *views)
    found = [(view, value) for view, text in texts.items() for value in _INVENTED if value in text]
    assert found == []


def test_a_gateway_that_does_not_answer_is_named(connect: Connect) -> None:
    texts = _read(connect(None), "dashboard", "resources")
    assert "reconnecting" in texts["bar"]
    assert "tier unknown" in texts["bar"]
    assert "The gateway doesn't answer" in texts["dashboard"]
    assert "not loaded" in texts["resources"]


def test_the_resources_come_from_the_gateway(connect: Connect) -> None:
    jobs = [{"job_id": "j1", "kind": "embed", "status": "running"}]
    answers = {**_NEW_HOME, "/spend": _SPEND, "/memory": {"groups": [_FACTS]}, "/jobs/active": jobs}
    text = _read(connect(answers), "resources")["resources"]
    assert "9k" in _row(text, "input")
    assert "1k" in _row(text, "output")
    assert "$0.07 today" in text
    assert "$0.04" in _row(text, "model-x")
    assert "model calls" not in text  # The gateway doesn't count background calls.
    assert _row(text, "running tasks").split() == ["running", "tasks", "1"]
    assert _row(text, "approvals waiting").split()[-1] == "0"
    assert _row(text, "About you").split()[-2:] == ["1", "fact"]


def test_the_days_total_is_not_shown_as_a_model(connect: Connect) -> None:
    """Without an open session, the gateway sends the day's total as the model durable-ledger."""
    ledger = {"name": "durable-ledger", "tokens": 0, "cost": 0.5}
    spend = {"turns": [], "models": [ledger], "cumulative_usd": 0.5}
    text = _read(connect({**_NEW_HOME, "/spend": spend}), "resources")["resources"]
    assert "$0.50 today" in text
    assert "durable" not in text


@pytest.mark.parametrize(
    ("jobs", "state"), [([], "Hachi is on watch"), ([{"status": "running"}], "Hachi is working")]
)
def test_the_dashboard_says_whether_hachi_works(
    connect: Connect, jobs: list[dict[str, str]], state: str
) -> None:
    assert state in _read(connect({**_NEW_HOME, "/jobs/active": jobs}), "dashboard")["dashboard"]


def test_the_audit_is_newest_first_and_has_no_made_up_time(connect: Connect) -> None:
    app = connect({**_NEW_HOME, "/permissions/audit": _AUDIT})
    entries = app.cockpit_data.audit()
    assert [entry.target for entry in entries] == ["new.txt", "old.txt"]
    assert {entry.ts for entry in entries} == {"\N{EM DASH}"}


def test_the_side_panel_shows_the_spend_of_this_conversation(connect: Connect) -> None:
    """The panel stayed at 0 tokens and $0.00, or showed what all sessions cost."""

    async def _main() -> None:
        async with connect({**_NEW_HOME, "/spend": _SPEND}).run_test(size=(120, 40)) as pilot:
            chat = pilot.app.screen.query_one(ChatView)
            rail = chat.query_one("#chat-rail", Static)
            assert "$" not in str(rail.render())
            chat._session_id = "s1"
            chat.refresh_rail()
            assert _row(str(rail.render()), "tokens").split()[-1] == "10,000"
            assert _row(str(rail.render()), "spend").split()[-1] == "$0.04"

    asyncio.run(_main())


def test_a_change_that_the_gateway_refuses_is_not_called_done(connect: Connect) -> None:
    """The cockpit said "applied", "reverted", and "model changed" whatever came back."""
    answers = {
        **_NEW_HOME,
        "/authoring/targets": [{"name": "brain.og", "path": "brain.og", "kind": "skill"}],
        "/models": [{"id": "model-x"}, {"id": "model-y"}],
    }
    app = connect(answers)
    toasts: list[str] = []

    async def _main() -> None:
        async with app.run_test() as pilot:
            screen = pilot.app.screen
            assert isinstance(screen, CockpitScreen)
            screen.notify_toast = lambda text, **_kwargs: toasts.append(text)  # type: ignore[method-assign]
            await pilot.press("escape", "g", "g", "a", "v", "g", "s", "m")

    asyncio.run(_main())
    assert toasts == [
        "no change waits for brain.og",
        "no change to take back in brain.og",
        "model not changed",
    ]


def test_the_demo_says_that_its_data_is_sample_data() -> None:
    assert "sample data" in _read(CockpitApp(), "dashboard")["bar"]
