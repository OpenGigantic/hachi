"""The most important uses of the web UI, in the desktop app and in both engines.

No test tool can reach the page in the app, so all of them run the same script in the page.
The app opens a window on your screen, so its test runs only with HACHI_WINDOW_TESTS=1, after
`cargo build` in `desktop`.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.web_ui.desktop_app import PROGRAM, Control, make_build, run_app
from tests.e2e.web_ui.served import Answer, ServedWebUi, serve

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.sync_api import Browser

_PATIENCE_SECONDS = 30
_POLL_SECONDS = 0.05
MESSAGE, SEND, STOP = "Message Hachi", "Send message", "Stop generating"
PAGES = {
    "Work": "Work",
    "The leash": "The leash",
    "Memory": "Memory",
    "The library": "The library",
    "OG explorer": "OG explorer",
    "Authoring": "Authoring",
    "Integrations": "Integrations",
    "Review": "Review",
    "Settings": "Settings",
}


class Person:
    """Uses the page through `in_page.js`, and waits for each thing before using it."""

    def __init__(self, evaluate: Callable[..., Any], web_ui: ServedWebUi) -> None:
        self._evaluate = evaluate
        self._web_ui = web_ui

    def wait_until(self, what: str, is_true: Callable[[], bool]) -> None:
        deadline = time.monotonic() + _PATIENCE_SECONDS
        while not is_true():
            assert time.monotonic() < deadline, f"waited too long for {what} in {self.text()}"
            time.sleep(_POLL_SECONDS)

    def has(self, role: str, name: str) -> bool:
        return bool(self._evaluate("inPage.has", [role, name]))

    def text(self) -> str:
        return str(self._evaluate("inPage.text"))

    def theme(self) -> object:
        return self._evaluate("() => document.documentElement.dataset.theme")

    def sees(self, text: str) -> None:
        self.wait_until(repr(text), lambda: text in self.text())

    def finds(self, role: str, name: str) -> None:
        self.wait_until(f"{role} {name}", lambda: self.has(role, name))

    def clicks(self, role: str, name: str) -> None:
        self.finds(role, name)
        self._evaluate("inPage.click", [role, name])

    def types(self, name: str, text: str) -> None:
        self.finds("textbox", name)
        self._evaluate("inPage.type", ["textbox", name, text])

    def presses(self, role: str | None, name: str | None, key: str, **more: bool) -> None:
        self._evaluate("inPage.press", [role, name, key, more])

    def attaches(self, *files: tuple[str, str, str]) -> None:
        self._evaluate("inPage.attach", files)

    def says(self, text: str, *answers: Answer) -> None:
        self._web_ui.answers[:] = answers
        self.types(MESSAGE, text)
        self.wait_until(
            "the message to be ready",
            lambda: bool(self._evaluate("inPage.isEnabled", ["button", SEND])),
        )
        self.clicks("button", SEND)

    def reloads(self) -> None:
        # The delay lets the page answer before it goes.
        script = "() => { window.isOldPage = true; setTimeout(() => location.reload(), 200); }"
        self._evaluate(script)

        def _is_new() -> bool:
            try:
                return bool(self._evaluate("() => !window.isOldPage && !!window.inPage"))
            except Exception:  # The page that was asked is gone.
                return False

        self.wait_until("the page to load again", _is_new)


def walk_critical_path(person: Person, web_ui: ServedWebUi, outside: Path) -> None:
    person.sees("connected")

    for link, heading in PAGES.items():
        person.clicks("link", link)
        person.finds("heading", heading)
    # In the app, the page starts with the theme of the Mac.
    first_theme = person.theme()
    person.clicks("switch", "Dark mode")
    person.wait_until("the other theme", lambda: person.theme() != first_theme)
    chosen_theme = person.theme()
    person.clicks("link", "Home")

    end = threading.Event()
    person.says("Tell me a story", Answer("Once upon a time", end=end))
    person.sees("Once upon a time")
    person.finds("button", STOP)
    person.clicks("button", STOP)
    person.finds("button", SEND)
    end.set()

    person.says("Fail", Answer(status=400))
    person.sees("The model is broken.")
    web_ui.answers[:] = [Answer("Now it works.")]
    person.clicks("button", "Retry")
    person.sees("Now it works.")
    person.finds("button", SEND)

    person.attaches(
        ("one.txt", "The first secret is blue.", "text/plain"),
        ("two.txt", "The second secret is red.", "text/plain"),
    )
    person.finds("button", "Remove one.txt")
    person.finds("button", "Remove two.txt")
    person.says("What are the secrets?", Answer("Blue and red."))
    person.sees("Blue and red.")
    person.finds("button", SEND)
    body = web_ui.model.last_chat["body"]
    assert "The first secret is blue." in body
    assert "The second secret is red." in body

    call = {"name": "write_file", "input": {"path": str(outside), "content": "from the model"}}
    person.says("Write a file", Answer(call=call), Answer("The file is there."))
    person.clicks("button", "Allow once")
    person.sees("The file is there.")
    person.finds("button", SEND)
    assert outside.read_text(encoding="utf-8") == "from the model"

    person.types(MESSAGE, "/")
    person.finds("listbox", "Slash commands")
    person.types(MESSAGE, "")
    person.presses(None, None, "k", metaKey=True)
    person.finds("dialog", "Command palette")
    person.clicks("button", "Close command palette")

    person.reloads()
    person.sees("The file is there.")
    person.clicks("link", "Settings")
    person.finds("heading", "Settings")
    assert person.theme() == chosen_theme


def test_the_critical_path_works_in_an_engine(browser: Browser, tmp_path: Path) -> None:
    build = make_build(tmp_path / "build")
    context = browser.new_context(color_scheme="light")
    context.route("https://**", lambda route: route.abort())
    page = context.new_page()
    (tmp_path / "home").mkdir()
    with serve(tmp_path / "home", build=build) as web_ui:
        page.goto(web_ui.address())
        walk_critical_path(Person(page.evaluate, web_ui), web_ui, tmp_path / "written.txt")
    context.close()


@pytest.mark.skipif(
    os.environ.get("HACHI_WINDOW_TESTS") != "1", reason="opens a window: set HACHI_WINDOW_TESTS=1"
)
def test_the_critical_path_works_in_the_app(tmp_path: Path) -> None:
    assert PROGRAM.exists(), "build the app first: cargo build in desktop"
    control = Control()
    folder = tmp_path.resolve()
    build = make_build(folder / "build", control)
    (folder / "home").mkdir()
    with serve(folder / "home", build=build) as web_ui, run_app(web_ui):
        walk_critical_path(Person(control.evaluate, web_ui), web_ui, folder / "written.txt")
    control.shutdown()
    control.server_close()
