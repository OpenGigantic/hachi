#!/usr/bin/env python3
"""Compare the pages of two builds of the web UI, and picture what differs.

It opens every page of both builds with sample data, in dark, in light, and at phone size.
For each page that looks different, it saves one picture with the old page, the new page,
and the difference in red. A difference is for a reviewer to judge, so it isn't an error.
These problems of the new build are errors:

- A page has a script error.
- A page is wider than the screen.
- A page calls another server.

Usage:
    VITE_HACHI_USE_MOCKS=true npm run --prefix frontend build -- --outDir <folder>
    uv run --extra browser python scripts/compare_screens.py <old> <new> <pictures>
"""

from __future__ import annotations

import argparse
import functools
import io
import re
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from PIL import Image, ImageChops

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Route

PAGES = {
    "home": "/",
    "work": "/work",
    "approvals": "/approvals",
    "memory": "/memory",
    "skills": "/skills",
    "og-explorer": "/og",
    "authoring": "/authoring",
    "integrations": "/integrations",
    "review": "/review",
    "run": "/run",
    "settings": "/settings",
    "settings-permissions": "/settings/permissions",
    "settings-models": "/settings/models",
    "settings-spending": "/settings/spending",
    "settings-voice": "/settings/voice",
}
ENGINES = ("chromium", "webkit")
WORKERS = 4
# The sample data shows times that count from now, so both builds see the same moment.
NOW = "2027-01-04T09:30:00Z"
EARLIER = "2027-01-04T09:00:00Z"  # A clock can only be stopped at a later time.
# The clock of the page stands still, except for this long after it loads.
SETTLE_MS = 1500
TALLEST_PAGE = 4000
# Browsers round the edges of letters differently from run to run.
COLOR_TOLERANCE = 12
STILL_TRIES = 10
STILL_MS = 150
GAP = 16
GAP_COLOR = (128, 128, 128)
CHANGED_COLOR = (255, 0, 0)

# How far the content of any scrolling part goes past its box.
_HIDDEN_HEIGHT = """() => Math.max(0, ...[...document.querySelectorAll('*')]
    .filter((e) => /auto|scroll/.test(getComputedStyle(e).overflowY))
    .map((e) => e.scrollHeight - e.clientHeight))"""
_TOO_WIDE = "() => document.documentElement.scrollWidth - innerWidth"


@dataclass(frozen=True)
class Look:
    """One way to show the pages."""

    name: str
    theme: Literal["dark", "light"]
    width: int
    height: int


LOOKS = (
    Look("dark", "dark", 1280, 820),
    Look("light", "light", 1280, 820),
    Look("phone", "dark", 390, 844),
)


@dataclass(frozen=True)
class Shot:
    """A picture of a page, and what is wrong with the page."""

    name: str
    image: Image.Image
    problems: tuple[str, ...]


class _BuildServer(ThreadingHTTPServer):
    """Takes the many connections that several browsers open at once."""

    request_queue_size = 128


class _BuildHandler(SimpleHTTPRequestHandler):
    """Serves a build, and its index for every address that isn't a file."""

    def send_head(self) -> io.BytesIO | None:  # type: ignore[override]
        """Answer with the file or the index."""
        if not Path(self.translate_path(self.path)).is_file():
            self.path = "/index.html"
        return super().send_head()  # type: ignore[return-value]

    def log_message(self, format: str, *args: object) -> None:
        """Keep the server quiet."""


@contextmanager
def _served(build: Path) -> Iterator[str]:
    handler = functools.partial(_BuildHandler, directory=str(build))
    server = _BuildServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def compare(old: Image.Image, new: Image.Image) -> Image.Image | None:
    """Return the old page, the new page, and the difference side by side.

    Returns None when a person sees no difference.
    """
    size = (max(old.width, new.width), max(old.height, new.height))
    before, after = (Image.new("RGB", size, GAP_COLOR) for _ in range(2))
    before.paste(old)
    after.paste(new)
    bands = ImageChops.difference(before, after).split()
    strongest = functools.reduce(ImageChops.lighter, bands)
    mask = strongest.point(lambda value: 255 if value > COLOR_TOLERANCE else 0)
    if old.size == new.size and mask.getbbox() is None:
        return None
    marked = Image.blend(after, Image.new("RGB", size, GAP_COLOR), 0.7)
    marked.paste(CHANGED_COLOR, mask=mask)
    sheet = Image.new("RGB", (3 * size[0] + 2 * GAP, size[1]), GAP_COLOR)
    for position, image in enumerate((before, after, marked)):
        sheet.paste(image, (position * (size[0] + GAP), 0))
    return sheet


def report(engine: str, changed: list[str], problems: list[str], total: int) -> str:
    """Return the result as Markdown for the summary of the run."""
    lines = [f"## Pages in {engine}", "", f"{len(changed)} of {total} pictures differ."]
    lines += [f"- {name}" for name in changed]
    if problems:
        lines += ["", "Problems in the new build:", ""]
        lines += [f"- {problem}" for problem in problems]
    return "\n".join(lines) + "\n"


def _picture(page: Page) -> Image.Image:
    """Picture the page once two pictures in a row are the same."""
    last = b""
    for _ in range(STILL_TRIES):
        current = page.screenshot(animations="disabled", caret="hide")
        if current == last:
            break
        last = current
        page.wait_for_timeout(STILL_MS)
    return Image.open(io.BytesIO(last)).convert("RGB")


def _shoot(browser: Browser, address: str, look: Look, page_name: str) -> Shot:
    context = browser.new_context(
        viewport={"width": look.width, "height": look.height},
        color_scheme=look.theme,
        reduced_motion="reduce",
        locale="en-US",
        timezone_id="UTC",
    )
    saved = f'{{"state":{{"theme":"{look.theme}","operator":false}},"version":1}}'
    context.add_init_script(f"localStorage.setItem('hachi-store', '{saved}')")
    page = context.new_page()
    page.clock.install(time=EARLIER)
    page.clock.pause_at(NOW)
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(f"script error: {error}"))

    def refuse(route: Route) -> None:
        problems.append(f"calls {urlsplit(route.request.url).hostname}")
        route.abort()

    # The last route that fits an address gets it.
    page.route(re.compile(rf"^https?://(?!{re.escape(address.partition('//')[2])}/)"), refuse)
    page.route(f"{address}/api/**", lambda route: route.fulfill(status=404, json={}))
    page.goto(address + PAGES[page_name], wait_until="networkidle")
    page.clock.run_for(SETTLE_MS)
    page.locator("#hachi-main").wait_for()
    page.evaluate("() => document.fonts.ready.then(() => null)")
    height = min(TALLEST_PAGE, look.height + int(page.evaluate(_HIDDEN_HEIGHT)))
    page.set_viewport_size({"width": look.width, "height": height})
    image = _picture(page)
    if (extra := int(page.evaluate(_TOO_WIDE))) > 0:
        problems.append(f"{extra}px wider than the screen")
    context.close()
    return Shot(f"{page_name}-{look.name}", image, tuple(dict.fromkeys(problems)))


def _shoot_look(engine: str, channel: str | None, address: str, look: Look) -> list[Shot]:
    """Picture every page in one look, in a browser of its own, because threads can't share one."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(channel=channel)
        try:
            return [_shoot(browser, address, look, name) for name in PAGES]
        finally:
            browser.close()


def main() -> int:
    """Compare two builds, and return 1 when the new one has a problem."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("old", type=Path, help="the build to compare with")
    parser.add_argument("new", type=Path, help="the build to check")
    parser.add_argument("pictures", type=Path, help="where the pictures go")
    parser.add_argument("--engine", choices=ENGINES, default="chromium")
    parser.add_argument("--channel", help="an installed browser, such as chrome")
    options = parser.parse_args()
    for build in (options.old, options.new):
        if not (build / "index.html").is_file():
            parser.error(f"{build} holds no build of the web UI")
    options.pictures.mkdir(parents=True, exist_ok=True)

    with (
        _served(options.old) as old,
        _served(options.new) as new,
        ThreadPoolExecutor(WORKERS) as pool,
    ):
        shoot = functools.partial(_shoot_look, options.engine, options.channel)
        jobs = [[pool.submit(shoot, address, look) for look in LOOKS] for address in (old, new)]
        before, after = ([shot for job in side for shot in job.result()] for side in jobs)

    changed = []
    for old_shot, new_shot in zip(before, after, strict=True):
        if sheet := compare(old_shot.image, new_shot.image):
            changed.append(new_shot.name)
            sheet.save(options.pictures / f"{options.engine}-{new_shot.name}.png")
    problems = [f"{shot.name}: {problem}" for shot in after for problem in shot.problems]
    text = report(options.engine, changed, problems, len(after))
    (options.pictures / f"{options.engine}.md").write_text(text, encoding="utf-8")
    print(text)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
