"""Tests for scripts/compare_screens.py, which pictures what changes in the web UI."""

from __future__ import annotations

from PIL import Image

from scripts.compare_screens import CHANGED_COLOR, COLOR_TOLERANCE, GAP, compare, report

INK, CANVAS = (28, 26, 32), (251, 247, 239)


def _page(size: tuple[int, int] = (40, 30)) -> Image.Image:
    return Image.new("RGB", size, CANVAS)


def test_equal_pages_give_no_picture() -> None:
    assert compare(_page(), _page()) is None


def test_a_color_that_nobody_sees_gives_no_picture() -> None:
    nearly = Image.new("RGB", (40, 30), tuple(band - COLOR_TOLERANCE for band in CANVAS))

    assert compare(_page(), nearly) is None


def test_one_changed_point_is_marked_next_to_both_pages() -> None:
    new = _page()
    new.putpixel((5, 7), INK)

    sheet = compare(_page(), new)

    assert sheet is not None
    assert sheet.size == (3 * 40 + 2 * GAP, 30)
    assert sheet.getpixel((5, 7)) == CANVAS
    assert sheet.getpixel((40 + GAP + 5, 7)) == INK
    assert sheet.getpixel((2 * (40 + GAP) + 5, 7)) == CHANGED_COLOR
    assert sheet.getpixel((2 * (40 + GAP) + 6, 7)) != CHANGED_COLOR


def test_a_longer_page_differs_although_the_start_is_the_same() -> None:
    sheet = compare(_page(), _page((40, 50)))

    assert sheet is not None
    assert sheet.height == 50


def test_the_report_names_the_changed_pages_and_the_problems() -> None:
    text = report("webkit", ["home-dark"], ["home-dark: script error: x"], 33)

    assert "## Pages in webkit" in text
    assert "1 of 33 pictures differ." in text
    assert "- home-dark\n" in text
    assert "- home-dark: script error: x" in text


def test_the_report_lists_no_problems_when_there_are_none() -> None:
    assert "Problems" not in report("webkit", [], [], 33)
