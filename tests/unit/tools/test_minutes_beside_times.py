"""BB-972 and BB-973: numbers without a unit were added to amounts in another one."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]


def _write(*cells: str) -> str:
    return "who,pause\n" + "".join(f"P{number},{cell}\n" for number, cell in enumerate(cells))


_IN_MINUTES = "to_number(pause, 'h:mm', 'min')"


@pytest.mark.parametrize(
    ("cells", "hours"),
    [
        pytest.param(("45", "0:45", "1:00", "30", "0:30"), "3.5", id="minutes and times"),
        pytest.param(("45", "45 דק", "1:00", "30"), "3", id="a unit in Hebrew"),
        pytest.param(("45", "0:45", "30 min", "2 h"), "4", id="four ways"),
        pytest.param(("480", "7h 50min", "8h 10min"), "24", id="hours with minutes"),
        pytest.param(("25", "0:25:00", "0:55:00"), "1.75", id="times with seconds"),
        pytest.param(("90", "2 h", "1 h"), "4.5", id="hours with a unit"),
    ],
)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(to_number(pause)) FROM data",
        "SELECT SUM(to_number(pause, 'h:mm')) FROM data",
        "SELECT SUM(to_number(pause, 'h')) FROM data",
        "SELECT MAX(pause) FROM data",
        "SELECT who FROM data ORDER BY pause DESC LIMIT 1",
    ],
)
def test_minutes_are_not_added_to_hours(
    ask: Ask, cells: tuple[str, ...], hours: str, sql: str
) -> None:
    """45 and 0:45 made 45.75, and the longest break was the one of 45 minutes, not of an hour."""
    text = _write(*cells)

    refused = ask(text, sql)

    assert "'h:mm', 'min') to get hours if " in refused
    assert "(or 'h' if it is in hours)" in refused
    assert ask(text, f"SELECT SUM({_IN_MINUTES}) FROM data") == hours


@pytest.mark.parametrize(
    ("form", "total", "longest"),
    [
        ("'h:mm', 'min'", "6.25", "P2"),
        ("'m:ss', 's'", "6.25", "P2"),
        ("'h:mm', 'h'", "186.2", "P1"),
    ],
)
def test_the_question_says_what_the_numbers_are(
    ask: Ask, form: str, total: str, longest: str
) -> None:
    laps = _write("1:30", "95", "1:42", "88")

    assert ask(laps, f"SELECT SUM(to_number(pause, {form})) FROM data") == total
    order = f"ORDER BY to_number(pause, {form}) DESC LIMIT 1"
    assert ask(laps, f"SELECT who FROM data {order}") == longest


def test_minutes_with_their_unit_are_converted(ask: Ask) -> None:
    """45 min and 0:45 made 45.75, and to_number(pause, 'h:mm') found no number in 45 min."""
    text = _write("45 min", "0:45", "1h 30min", "2 h")

    assert "to_number(..., 'h:mm') to get hours if '0:45' begins with hours" in ask(
        text, "SELECT SUM(to_number(pause)) FROM data"
    )
    assert ask(text, "SELECT SUM(to_number(pause, 'h:mm')) FROM data") == "5"
    assert ask(text, "SELECT SUM(to_number(pause, 'm:ss')) FROM data") == "255.75"


def test_times_with_seconds_beside_minutes_are_converted(ask: Ask) -> None:
    text = _write("1:15:00", "45 min")

    assert "Use to_number(pause, 'min')" in ask(text, "SELECT SUM(to_number(pause)) FROM data")
    assert ask(text, "SELECT SUM(to_number(pause, 'h')) FROM data") == "2"
    assert ask(text, "SELECT SUM(to_number(pause, 'min')) FROM data") == "120"


@pytest.mark.parametrize(
    ("cells", "total"),
    [
        pytest.param(("7.5", "7:30", "8", "8:15"), "31.25", id="hours"),
        pytest.param(("3:45", "4", "2:30", "3"), "13.25", id="songs"),
        pytest.param(("7h30", "0:45", "8h"), "16.25", id="hours with an h"),
        pytest.param(("38:30", "40", "38"), "116.5", id="hours in a week"),
        pytest.param(("45", "45 min", "60", "30 min"), "180", id="minutes only"),
    ],
)
def test_numbers_as_large_as_the_times_are_added(
    ask: Ask, cells: tuple[str, ...], total: str
) -> None:
    text = _write(*cells)

    assert ask(text, "SELECT SUM(to_number(pause)) FROM data") == total


@pytest.mark.parametrize(
    ("cells", "total"),
    [
        pytest.param(("7.25", "7:30", "7.75", "8"), "30.5", id="decimals"),
        pytest.param(("7.15", "7h30", "7.45", "8"), "30.5", id="times with a point"),
    ],
)
def test_decimals_beside_times_stay_decimals(ask: Ask, cells: tuple[str, ...], total: str) -> None:
    """With 'h:mm', 7.25 beside 7.75 was 7 hours and 25 minutes."""
    assert ask(_write(*cells), "SELECT SUM(to_number(pause, 'h:mm')) FROM data") == total


def test_the_same_time_is_the_same_number(ask: Ask) -> None:
    text = _write("1:55", "115 min", "1h55", "0:35")
    longest = "SELECT COUNT(*) FROM data WHERE to_number(pause, 'h:mm') = 115 / 60.0"

    assert ask(text, longest) == "3"


@pytest.mark.parametrize(
    ("cells", "unit", "total"),
    [
        pytest.param(("500 g", "750", "250 g"), "kg", "1.5", id="grams"),
        pytest.param(("500 g", "750", "250 g"), "g", "1500", id="the same unit"),
        pytest.param(("90 min", "30"), "h", "2", id="minutes"),
        pytest.param(("1.5 l", "0.5", "2 l"), "ml", "4000", id="liters"),
    ],
)
def test_a_number_without_a_unit_has_that_of_its_column(
    ask: Ask, cells: tuple[str, ...], unit: str, total: str
) -> None:
    """Beside 500 g, 750 counted as 750 kg."""
    text = _write(*cells)

    assert ask(text, f"SELECT SUM(to_number(pause, '{unit}')) FROM data") == total
