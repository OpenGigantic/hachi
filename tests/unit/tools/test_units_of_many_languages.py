"""BB-931: the average of invoices in TL was 12.56 instead of 12,559."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[..., str]


def _table(*cells: str) -> str:
    return "id;c\n" + "".join(f"{number};{cell}\n" for number, cell in enumerate(cells, 1))


@pytest.mark.parametrize(
    ("cells", "total", "highest"),
    [
        (("12.450,00 TL", "8.700,50 TL", "", "₺920"), "22070.5", "12.450,00 TL"),
        (("R 500,00", "R1 250,50", "300", "R2 000"), "4050.5", "R2 000"),
        (("450 kr", "1.200:-", "3 200 kr", "900"), "5750", "3 200 kr"),
        (("24", "12 Fl.", "36", "4 Fl.", "30 Flaschen"), "106", "36"),
        (("12", "8 Plätze", "60", "6 Plätze"), "86", "60"),
        (("500 st", "20", "1.000 st", "75"), "1595", "1.000 st"),
        (("12 pzas", "1 pza", "30", "9 pzs"), "52", "30"),
        (("2 uds", "10 uds", "1 ud"), "13", "10 uds"),
        (("0 gg", "12 gg", "5 gg", "1 giorno"), "18", "12 gg"),
        (("2x", "10x", "1"), "13", "10x"),
        (("2 nights", "10 nights", "1 night"), "13", "10 nights"),
        (("5 個", "12 個"), "17", "12 個"),
        (("85 m2", "120 m2", "9 m²"), "214", "120 m2"),
        (("1.200 m3", "95,5 m3"), "1295.5", "1.200 m3"),
        (("950 sq ft", "2 150 sq. ft.", "1 200 sqft"), "4300", "2 150 sq. ft."),
        (("2,012,400 yen", "3,200 yen", "JPY 9,800", "-1,200"), "2024200", "2,012,400 yen"),
        (("₹1,01,500", "₹1,200/", "Rs. 300/-", "₹950"), "103950", "₹1,01,500"),
        (("3 \u0448\u0442.", "20 \u0448\u0442."), "23", "20 \u0448\u0442."),
    ],
)
def test_the_amounts_of_many_languages_are_read(
    ask: Ask, cells: tuple[str, ...], total: str, highest: str
) -> None:
    assert ask(_table(*cells), "SELECT SUM(to_number(c)) FROM data") == total
    assert ask(_table(*cells), "SELECT MAX(c) FROM data") == highest


@pytest.mark.parametrize(
    ("cells", "unit", "highest"),
    [
        (("45 dk", "1 sa", "1,5 sa", "90 dk"), "dk", "90"),
        (("30 min", "2 uur", "45 min"), "min", "120"),
        (("2 Wochen", "10 gün", "3 jours"), "day", "14"),
        (("750 gr", "0,9 kg", "2,5 kg"), "kg", "2.5"),
        (("85,5 kg", "1,2 ton", "950 kg"), "kg", "1200"),
        (("6 mesi", "1 anno", "2 anni"), "mesi", "24"),
    ],
)
def test_words_for_the_same_measure_are_converted(
    ask: Ask, cells: tuple[str, ...], unit: str, highest: str
) -> None:
    """The lightest parcel was 0.9 kg, because the one of 750 gr was left out."""
    answer = ask(_table(*cells), f"SELECT MAX(to_number(c, '{unit}')) FROM data")

    assert answer == highest


def test_an_american_ton_is_not_converted(ask: Ask) -> None:
    """It has 2,000 lb, and a tonne 2,205."""
    refused = ask(_table("2 tons", "500 lb"), "SELECT SUM(to_number(c, 'lb')) FROM data")

    assert "can't be converted" in refused


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT AVG(CAST(c AS REAL)) FROM data WHERE c IS NOT NULL",
        "SELECT SUM(c) FROM data",
        "SELECT id FROM data WHERE CAST(c AS REAL) > 100",
    ],
)
def test_a_turkish_amount_is_not_cut_at_its_point(ask: Ask, sql: str) -> None:
    refused = ask(_table("12.450,00 TL", "8.700,50 TL", "", "23.100,00 TL"), sql)

    assert "Use to_number(c), which is 12450 for '12.450,00 TL'" in refused


@pytest.mark.parametrize(
    "cells",
    [
        ("R2", "R10", "R1"),
        ("R101", "R12", "R7"),
        ("1st", "2nd", "10th", "11th"),
        ("21st", "2nd", "1st"),
        ("5 AD", "44 BC", "12 AD"),
        ("9 AM", "10 AM", "5 PM"),
        ("7 Samurai", "12 Monkeys", "9 Songs"),
        ("DIN 912", "DIN 7", "DIN 10"),
        ("5m2a", "12m2a"),
    ],
)
def test_names_with_a_number_stay_texts(ask: Ask, cells: tuple[str, ...]) -> None:
    assert ask(_table(*cells), "SELECT c FROM data ORDER BY c") == " / ".join(sorted(cells))
