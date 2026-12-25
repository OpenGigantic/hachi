"""BB-989: the length of a shift was wrong, because it looked like a time in the file."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHOP = "Tag;Von;Bis\nMo;8.00;18.30\nDi;8.00;18.30\nMi;10.30;18.30\nDo;8.00;20.15\nSa;9.45;14.00\n"
_BUS = "Tag;Von;Bis\nMo;08.10;16.35\nDi;07.55;15.40\nMi;09.05;17.20\nDo;08.25;12.10\n"
_RACE = (
    "name;Beginn;Ende\nAnn;6.41 Uhr;14.00 Uhr\nBen;8.15 Uhr;16.30 Uhr\nCem;10.40 Uhr;18.05 Uhr\n"
)
_LENGTH = "SELECT to_number(Bis, 'h:mm') - to_number(Von, 'h:mm') FROM data WHERE Tag = '{}'"


@pytest.mark.parametrize(
    ("table", "day", "hours"),
    [
        pytest.param(_SHOP, "Mo", "10.5", id="as long as 10.30 in the file"),
        pytest.param(_BUS, "Do", "3.75", id="five minutes, with zeros in front"),
    ],
)
def test_the_length_of_one_shift_is_asked_for(ask: Ask, table: str, day: str, hours: str) -> None:
    refused = ask(table, f"SELECT Bis - Von FROM data WHERE Tag = '{day}'")

    assert ("'h:mm') for the hours" if table == _SHOP else "Use to_number(Bis)") in refused
    assert ask(table, _LENGTH.format(day)) == hours


def test_every_length_of_a_shift_is_asked_for(ask: Ask) -> None:
    """Each length is also a time in the file, as in 18.30 - 8.00, which gives 10.3."""
    quarters = [f"{number // 4}.{number % 4 * 15:02}" for number in range(4, 56)]
    others = "".join(f"x;{one};{other}\n" for one, other in zip(quarters, quarters, strict=True))
    for hour in range(5, 11):
        for minute, last in (("00", "15"), ("00", "30"), ("15", "45"), ("30", "45")):
            for end in range(hour + 4, hour + 10):
                table = f"Tag;Von;Bis\nMo;{hour}.{minute};{end}.{last}\n{others}"

                refused = ask(table, "SELECT Bis - Von FROM data WHERE Tag = 'Mo'")

                assert "'h:mm') for the hours" in refused, table[:40]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT Tag FROM data ORDER BY Von, Tag",
        "SELECT Tag, Von, Bis FROM data WHERE Von >= 8.00",
        "SELECT MIN(Von), MAX(Bis) FROM data",
        "SELECT Tag FROM data WHERE to_number(Bis, 'h:mm') - to_number(Von, 'h:mm') >= 8",
    ],
)
def test_a_question_about_the_times_themselves_is_answered(ask: Ask, sql: str) -> None:
    assert "Error" not in ask(_SHOP, sql)


def test_the_mark_of_a_time_is_not_seen_in_a_sum(ask: Ask) -> None:
    for start in range(5, 12):
        for minute in range(5, 60, 5):
            table = f"name,Start,End\nA,{start}.{minute:02} Uhr,16.40 Uhr\nB,6.20 Uhr,15.35 Uhr\n"

            hours = ask(table, "SELECT SUM(to_number(End) - to_number(Start)) FROM data")

            assert float(hours) == pytest.approx(16 + 2 / 3 - start - minute / 60 + 9.25)


def test_dates_without_a_year_can_be_sorted(ask: Ask) -> None:
    table = "Projekt;Von;Bis\nA;01.05;14.07\nB;08.10;22.12\nC;03.02;09.04\n"

    assert (
        ask(table, "SELECT Projekt, Bis FROM data ORDER BY Bis")
        == "C | 09.04 / A | 14.07 / B | 22.12"
    )


@pytest.mark.parametrize("time", ["7.30 Uhr", "7.30", "7:30"])
def test_the_first_hour_of_a_group_is_no_text(ask: Ask, time: str) -> None:
    earliest = "SELECT name FROM data GROUP BY name HAVING MIN(to_number(Beginn, 'h:mm')) < {}"

    refused = ask(_RACE, earliest.format(f"'{time}'"))

    assert f"Write the number without quotes, which is 7.5 for '{time}'" in refused
    assert ask(_RACE, earliest.format("7.5")) == "Ann"


def test_the_description_says_that_these_can_be_times(ask: Ask) -> None:
    """The answer has 18.3 for 18.30, and nothing told what that is."""
    described = ask(_SHOP, "SELECT no_such_column FROM data")

    assert "Bis (number, or times such as '18.30'; as numbers, they have no zero" in described
    assert "to_number(Bis, 'h:mm') gives the hours)" in described


def test_a_price_has_no_such_description(ask: Ask) -> None:
    prices = "item;price\nTea;18.30\nMilk;7.45\nPie;9.15\n"

    assert "price (number)" in ask(prices, "SELECT no_such_column FROM data")
