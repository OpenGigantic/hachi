"""BB-878: ids, grades, and dates that look like amounts, but stand for themselves."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    Ask = Callable[[str, str], str]

_LONG_IDS = ["1745678901234567801", "1745678901234567802", "1745678901234567803"]
_CODES = {
    "long ids": _LONG_IDS,
    "ages": ["18", "18+", "65+", "7"],
    "grades": ["2", "2+", "2-", "1-"],
    "better grades": ["2", "2-", "1-"],
    "days": ["1.1.", "1.10.", "3.1.", "3.10."],
    "chapters": ["1.", "1.1.", "1.10.", "2."],
    "pairs": ["1,2", "1,20", "3"],
    "shares and numbers": ["10%", "10", "5%"],
    "versions": ["3.1+", "3.10+", "3.9+"],
}


def _write(codes: list[str]) -> str:
    return "code,n\n" + "".join(f'"{code}",{number}\n' for number, code in enumerate(codes))


@pytest.mark.parametrize("codes", _CODES.values(), ids=_CODES)
def test_different_codes_are_not_the_same(ask: Ask, codes: list[str]) -> None:
    table = _write(codes)

    assert ask(table, "SELECT COUNT(DISTINCT code) FROM data") == str(len(codes))
    assert ask(table, "SELECT COUNT(*) FROM (SELECT code FROM data GROUP BY code)") == str(
        len(codes)
    )
    assert ask(table, "SELECT COUNT(*) FROM data a JOIN data b USING (code)") == str(len(codes))
    for number, code in enumerate(codes):
        assert ask(table, f"SELECT n FROM data WHERE code = '{code}'") == str(number)


def test_the_advice_for_codes_can_be_followed(ask: Ask) -> None:
    table = _write(["10", "10+", "5", "9+"])

    assert "Use to_number(code)" in ask(table, "SELECT n FROM data ORDER BY code DESC LIMIT 1")
    assert "CAST(... AS TEXT)" in ask(table, "SELECT n FROM data ORDER BY code DESC LIMIT 1")
    assert ask(table, "SELECT n FROM data ORDER BY to_number(code) DESC, n DESC") == "1 / 0 / 3 / 2"
    assert ask(table, "SELECT n FROM data ORDER BY CAST(code AS TEXT) DESC") == "3 / 2 / 1 / 0"


@pytest.mark.parametrize(
    "amounts",
    [
        ["1,200.50", "950", "80.00"],
        ["1.200,-", "950,-", "80,00"],
        ["950.00", "1,200.50-", "80.00"],
        ["950.00", "(1,200.50)", "80.00"],
        ["1'200.\u2013", "950.\u2013", "80.\u2013"],
        ["10%", "5%", "7.5%"],
        ["3 kg", "1,25 kg", "2,5 kg"],
        ["12,50 \u20ac", "9,5 \u20ac", "10 \u20ac"],
    ],
)
def test_amounts_still_go_by_their_value(ask: Ask, amounts: list[str]) -> None:
    assert ask(_write(amounts), "SELECT n FROM data ORDER BY code DESC LIMIT 1") == "0"
