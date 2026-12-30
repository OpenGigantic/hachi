"""The engines and pages for the tests of the web UI."""

from __future__ import annotations

import os
import pwd
import re
import sys
from collections.abc import Iterator
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.e2e.web_ui.served import REPO, ServedWebUi, serve

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page


def pytest_ignore_collect(config: pytest.Config) -> bool | None:
    """Leave these tests out unless you name them and have the browser extra.

    Playwright keeps an event loop running in the process, with which every later test that
    calls ``asyncio.run`` fails.
    """
    here = Path(__file__).parent
    folder = config.invocation_params.dir
    named = [(folder / argument.split("::")[0]).resolve() for argument in config.args]
    is_named = any(path.is_relative_to(here) for path in named)
    return None if is_named and find_spec("playwright") else True


# What engines report like a script error although it is none: a request that WebKit cancels for
# a reload or a new address, and a layout that takes one more frame to settle.
_HARMLESS = (
    "due to access control checks.",
    "ResizeObserver loop completed with undelivered notifications.",
)

ENGINES = ("webkit", "chromium")
OUTSIDE = re.compile(r"^https?://(?!127\.0\.0\.1[:/])")
WIDE = {"width": 1280, "height": 820}


def _find_browsers() -> str:
    """Return where Playwright keeps its browsers, although the tests have a home of their own."""
    cache = "Library/Caches" if sys.platform == "darwin" else ".cache"
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return os.environ.get("PLAYWRIGHT_BROWSERS_PATH", str(home / cache / "ms-playwright"))


@pytest.fixture(scope="session")
def browsers() -> Iterator[dict[str, Browser]]:
    """Start both engines, or skip where one of them or a build of the web UI is missing."""
    from playwright.sync_api import Error, sync_playwright

    if not (REPO / "frontend/dist/index.html").is_file():
        pytest.skip("needs the built web UI: npm run build --prefix frontend")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PLAYWRIGHT_BROWSERS_PATH", _find_browsers())
        with sync_playwright() as playwright:
            try:
                running = {name: getattr(playwright, name).launch() for name in ENGINES}
            except Error as error:
                if "Executable doesn't exist" not in str(error):
                    raise
                pytest.skip(f"needs the browsers: playwright install {' '.join(ENGINES)}")
            yield running
            for browser in running.values():
                browser.close()


@pytest.fixture(params=ENGINES)
def browser(request: pytest.FixtureRequest, browsers: dict[str, Browser]) -> Browser:
    """Return one engine. Each test runs in WebKit, as in the desktop app, and in Chromium."""
    return browsers[request.param]


@pytest.fixture
def browser_name(browser: Browser) -> str:
    return browser.browser_type.name


@pytest.fixture(scope="module")
def web_ui(
    browsers: dict[str, Browser], tmp_path_factory: pytest.TempPathFactory
) -> Iterator[ServedWebUi]:
    """Serve the web UI for the tests of one file."""
    with serve(tmp_path_factory.mktemp("home")) as served:
        yield served
        assert served.calls_outside() == []


@pytest.fixture
def page(browser: Browser, web_ui: ServedWebUi) -> Iterator[Page]:
    """Return an empty tab that reaches only the gateway, and fail if a script in it fails."""
    web_ui.answers.clear()
    context = browser.new_context(viewport=WIDE, locale="en-US")
    context.set_default_timeout(20_000)

    # Only these pass through Python. A request to the gateway would have to wait there while a
    # test waits for its effect.
    context.route(OUTSIDE, lambda route: route.abort())
    tab = context.new_page()
    errors: list[str] = []
    tab.on("pageerror", lambda error: errors.append(str(error)))
    yield tab
    context.close()
    assert [error for error in errors if not error.endswith(_HARMLESS)] == []
