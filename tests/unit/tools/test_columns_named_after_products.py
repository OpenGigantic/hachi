"""BB-990: the cells say whether a column named iOS has versions or shares, not the name."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]

_SHARES = (
    "country,iOS,Android\nUS,57.39,42.3\nDE,38.5,60.92\nJP,68.9,30.88\nFR,35.25,64.2\n"
    "UK,51.6,48.01\nCA,60.12,39.4\nSE,60.7,38.95\n"
)
_PESOS = "item,PHP\nCoffee,141.5\nRice,62.25\nMilk,101.9\nBread,101.35\nEggs,124.5\n"


def _write(name: str, cells: str) -> str:
    return f"id;{name}\n" + "".join(f"{n};{cell}\n" for n, cell in enumerate(cells.split("|")))


def test_shares_are_sorted_as_numbers(ask: Ask) -> None:
    order = ask(_SHARES, "SELECT country FROM data ORDER BY iOS DESC")

    assert order == "JP / SE / CA / US / UK / DE / FR"
    assert ask(_SHARES, "SELECT MAX(Android) FROM data") == "64.2"
    assert ask(_SHARES, "SELECT country FROM data WHERE Android > 60.5 ORDER BY 1") == "DE / FR"


def test_prices_in_pesos_are_numbers(ask: Ask) -> None:
    cheap = ask(_PESOS, "SELECT item FROM data WHERE PHP BETWEEN 100 AND 101.5")

    assert cheap == "Bread"
    assert ask(_PESOS, "SELECT SUM(PHP) FROM data") == "531.5"


@pytest.mark.parametrize(
    ("name", "cells", "highest"),
    [
        ("python", "3.9|3.10|3.8|3.12", "3.12"),
        ("python", "3.9|3.13rc1|3.12", "3.13rc1"),
        ("node", "18.20|20.9|20.11|18.19|20.10", "20.11"),
        ("PHP", "7.4|8.10|8.2|8.9", "8.10"),
        ("iOS", "16.7.10|16.7.9|15.8", "16.7.10"),
        ("kernel", "5.4|5.15|5.10|4.19", "5.15"),
        ("firmware", "1.9|1.10", "1.10"),
        ("Android version", "57.39|57.4", "57.39"),
    ],
)
def test_versions_of_a_product_keep_their_order(
    ask: Ask, name: str, cells: str, highest: str
) -> None:
    assert ask(_write(name, cells), f'SELECT MAX("{name}") FROM data') == highest


@pytest.mark.parametrize("name", ["OZ", "Oz", "Step", "step"])
@pytest.mark.parametrize("cells", ["1.1|1.3|1.9|2.2|2.11", "2.3|1.1|1.10|1.9|2.1|1.2"])
def test_places_with_gaps_keep_their_order(ask: Ask, name: str, cells: str) -> None:
    rows = ask(_write(name, cells), f"SELECT {name} FROM data ORDER BY {name}").split(" / ")

    assert rows == sorted(cells.split("|"), key=lambda cell: [int(p) for p in cell.split(".")])


@pytest.mark.parametrize(
    ("name", "cells", "order"),
    [
        ("Oz", "1.5|1.50|1.25|1.75", "1.25 / 1.5 / 1.5 / 1.75"),
        ("OZ", "8.5|16.90|16.9|8.25|12|2", "2 / 8.25 / 8.5 / 12 / 16.9 / 16.9"),
        ("step", "0.1|0.05|0.25|0.125", "0.05 / 0.1 / 0.125 / 0.25"),
        ("Step", "0.1|0.10|0.9|0.11", "0.1 / 0.1 / 0.11 / 0.9"),
    ],
)
def test_ounces_and_steps_of_a_number_stay_numbers(
    ask: Ask, name: str, cells: str, order: str
) -> None:
    assert ask(_write(name, cells), f"SELECT {name} FROM data ORDER BY {name}") == order
