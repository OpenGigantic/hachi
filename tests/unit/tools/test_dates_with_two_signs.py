"""BB-984: beside 03/14/2026, 12.03.2026 was a day in December, without a word."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_IN_MARCH = "SELECT SUM(fee) FROM data WHERE strftime('%m', to_date(day{order})) = '03'"


def _write(*days: str) -> str:
    """Return a table with a fee of 1, 10, 100, and so on for each of the days."""
    return "day,fee\n" + "".join(f"{day},{10**place}\n" for place, day in enumerate(days))


@pytest.mark.parametrize(
    ("days", "fees"),
    [
        (("03/14/2026", "25.03.2026", "03/09/2026", "12.03.2026"), "1111"),
        (("03/14/2026", "25.03.2026", "09.03.2026", "12/03/2026"), "111"),
        (("25.03.2026", "24.12.2026", "03/09/2026", "09/03/2026"), "1001"),
        (("14/03/2026", "28/02/2026", "12-03-2026", "09.03.2026"), "1101"),
        (("03-14-2026", "02-28-2026", "12/03/2026", "03/09/2026"), "1001"),
        (("03.14.2026", "02.28.2026", "12.03.2026", "03.09.2026"), "1001"),
    ],
)
def test_the_dates_with_the_same_sign_tell_what_comes_first(
    ask: Ask, days: tuple[str, ...], fees: str
) -> None:
    assert ask(_write(*days), _IN_MARCH.format(order="")) == fees


@pytest.mark.parametrize(("order", "fees"), [("DMY", "1101"), ("MDY", "1001")])
def test_a_date_with_points_beside_american_ones_is_asked_for(
    ask: Ask, order: str, fees: str
) -> None:
    """The order in the question counts for that date only, because 03/09/2026 is clear."""
    table = _write("03/14/2026", "02/28/2026", "12.03.2026", "03/09/2026")

    refused = ask(table, _IN_MARCH.format(order=""))

    assert "'12.03.2026' can be two days. Use to_date(..., 'DMY') if" in refused
    assert "is 2026-03-12, or to_date(..., 'MDY') if it is 2026-12-03" in refused
    assert ask(table, _IN_MARCH.format(order=f", '{order}'")) == fees


@pytest.mark.parametrize("paid", ["", "2026-04-01"])
def test_a_date_with_points_in_the_question_is_asked_for_too(ask: Ask, paid: str) -> None:
    """A column with days such as 2026-04-01 doesn't tell what 12.03.2026 is."""
    table = f"day,fee,paid\n03/14/2026,1,{paid}\n02/28/2026,10,{paid}\n03/09/2026,100,{paid}\n"

    refused = ask(table, "SELECT SUM(fee) FROM data WHERE to_date(day) >= '12.03.2026'")

    assert "write '2026-03-12' or '2026-12-03' instead of '12.03.2026'" in refused


def test_a_wrong_order_is_still_refused_if_all_dates_are_clear(ask: Ask) -> None:
    table = _write("03/14/2026", "02/28/2026", "03/09/2026")

    refused = ask(table, _IN_MARCH.format(order=", 'DMY'"))

    assert "The other dates in the files show that '03/09/2026' is 2026-03-09" in refused
