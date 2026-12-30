"""A running app, or a Chrome with the same web UI, that the benchmark can use and measure."""

from __future__ import annotations

import logging
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from benchmarks.desktop import window
from benchmarks.desktop.home import Home, find_free_port
from benchmarks.desktop.launch import Program, spawn
from benchmarks.desktop.page import PageError, PageLink
from benchmarks.desktop.sampling import Snapshot, watch

logger = logging.getLogger(__name__)

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
SETTLE_S = 10.0
WINDOW_S = 10.0
_START_TIMEOUT_S = 90.0
_ATTEMPTS = 6
_PATIENCE_S = 60.0
# Chrome would otherwise ask for the keychain, and download parts of itself while it is measured.
_CHROME_FLAGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--use-mock-keychain",
    "--disable-component-update",
    "--window-size=1280,820",
)


@dataclass(frozen=True, slots=True)
class Reading:
    """The snapshots of one stage, and how the page was while they were taken."""

    snapshots: list[Snapshot]
    elements: int
    discarded: int


@dataclass(frozen=True, slots=True)
class Session:
    """An app with a window, the gateway behind it, and the page in it."""

    binary: Path
    app: Program
    gateway: Program
    home: Home
    page: PageLink

    def watch_at_rest(self, settle_s: float = SETTLE_S) -> list[Snapshot]:
        """Let the app settle, then take snapshots of it."""
        time.sleep(settle_s)
        return watch(self.app.pid, self.gateway.pid, WINDOW_S)

    def read_visible(self) -> Reading:
        """Measure the app at rest with its window in view.

        WebKit frees most of its drawing memory when other windows cover the page, so snapshots
        taken then don't count, and the measurement starts again once the page is in view.

        Raises:
            WindowError: If the window doesn't stay in view.
        """
        for discarded in range(_ATTEMPTS):
            started_at = time.monotonic()
            snapshots = self.watch_at_rest()
            state = self.page.look()
            if state.visible_s >= time.monotonic() - started_at - 1:
                return Reading(snapshots, state.elements, discarded)
            logger.warning("Other windows covered the app, so it is measured again")
            self._wait_until_visible()
        raise window.WindowError("Other windows kept covering the app. Leave its window in view.")

    def _wait_until_visible(self) -> None:
        """Wait for you to uncover the window, and bring it to the front if you don't."""
        deadline = time.monotonic() + _PATIENCE_S
        while not self.page.look().visible_s:
            if time.monotonic() > deadline:
                window.bring_to_front(self.app.pid)
                return
            time.sleep(1)

    def start_again(self) -> float:
        """Start the app a second time, which opens the window of the one that runs.

        Returns:
            The seconds until the new page could be used.

        Raises:
            PageError: If the window was already open, such as after a click on the Dock.
        """
        front = window.find_front_app()
        started_at = time.time()
        second = spawn([self.binary], self.home.create_environment(), self.home.log)
        state = self.page.wait_for_page(_START_TIMEOUT_S)
        second.stop()
        if state.received_at < started_at:
            raise PageError("Something else opened the window while it was closed.")
        window.step_aside(self.app.pid, front)
        return state.received_at - started_at


@contextmanager
def open_app(binary: Path) -> Iterator[tuple[Session, float]]:
    """Run the desktop app until the block ends.

    Yields:
        The session, and the seconds from the start of the app until the web UI could be used.
    """
    with _prepare_home() as (home, page):
        front = window.find_front_app()
        started_at = time.time()
        app = spawn([binary], home.create_environment(), home.log)
        try:
            try:
                state = page.wait_for_page(_START_TIMEOUT_S)
            except PageError as error:
                error.add_note(f"The app has ended: {app.has_ended()}. {home.read_logs()}")
                raise
            window.step_aside(app.pid, front)
            gateway = Program(home.read_gateway_pid())
            yield Session(binary, app, gateway, home, page), state.received_at - started_at
        finally:
            app.stop()
            # A signal ends the app without the cleanup of a normal quit.
            if home.has_gateway():
                Program(home.read_gateway_pid()).stop()


@contextmanager
def open_chrome() -> Iterator[tuple[Session, list[Snapshot]]]:
    """Run `hachi serve`, and a new Chrome with the web UI in its only other tab.

    Yields:
        The session, and snapshots of Chrome with an empty tab, before the web UI opened.
    """
    with _prepare_home() as (home, page):
        front = window.find_front_app()
        environment = home.create_environment()
        serve: list[str | Path] = [
            home.hachi,
            "serve",
            "--port",
            str(home.port),
            "--no-require-key",
        ]
        gateway = spawn(serve, environment, home.log)
        browser: list[str | Path] = [
            CHROME,
            f"--user-data-dir={home.folder / 'chrome'}",
            *_CHROME_FLAGS,
        ]
        chrome = spawn([*browser, "about:blank"], environment, home.log)
        try:
            home.wait_for_gateway(_START_TIMEOUT_S)
            session = Session(CHROME, chrome, gateway, home, page)
            empty = session.watch_at_rest()
            handover = spawn([*browser, home.web_ui], environment, home.log)
            page.wait_for_page(_START_TIMEOUT_S)
            handover.stop()
            window.step_aside(chrome.pid, front)
            yield session, empty
        finally:
            chrome.stop()
            gateway.stop()


@contextmanager
def _take_turn() -> Iterator[None]:
    """Wait until no test of the desktop app has a window open, and keep new ones waiting."""
    # Only macOS and Linux have this module, and the figures are also tested on Windows.
    import fcntl

    with (Path(tempfile.gettempdir()) / "hachi-desktop-tests.lock").open("w") as turn:
        fcntl.flock(turn, fcntl.LOCK_EX)
        yield


@contextmanager
def _prepare_home() -> Iterator[tuple[Home, PageLink]]:
    # A browser may still write to its folder for a moment after it has quit.
    folder = tempfile.TemporaryDirectory(prefix="hachi-desktop-", ignore_cleanup_errors=True)
    with _take_turn(), folder as path, PageLink() as page:
        home = Home(Path(path), find_free_port())
        home.prepare(page.address)
        yield home, page
