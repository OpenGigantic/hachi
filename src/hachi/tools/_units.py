"""The units that people write beside a number, such as kg, min, and €.

Only units in this list count. Many texts have a number and a word, such as ``12 Main St``, and
those stay texts.
"""

from __future__ import annotations

import unicodedata
from functools import lru_cache
from typing import NamedTuple


class Unit(NamedTuple):
    """A unit, under one name for all its spellings.

    Attributes:
        name: Its shortest usual name.
        kind: What it measures. Units of one kind can be converted.
        size: How many of the smallest unit of its kind it has.
        is_money: Whether it is a currency.
    """

    name: str
    kind: str
    size: float = 1
    is_money: bool = False


# The first spelling is the name. The sizes are those of the smallest unit of the kind.
_MEASURES: dict[str, dict[str, float]] = {
    "mass": {"mg": 1, "g gram grams": 1e3, "kg kilo kilos": 1e6, "t": 1e9}
    | {"oz": 28_349.523125, "lb lbs": 453_592.37},
    "length": {"mm": 1, "cm": 10, "m": 1e3, "km": 1e6}
    | {"ft": 304.8, "yd": 914.4, "mi mile miles": 1_609_344},
    "area": {"cm²": 1, "m² sqm": 1e4, "ha": 1e8, "km²": 1e10},
    "volume": {"ml": 1, "cl": 10, "l L": 1e3},
    "time": {"ms": 1, "s sec secs second seconds": 1e3, "min mins minute minutes Minuten": 6e4}
    | {"h hr hrs hour hours Std Stunde Stunden": 3.6e6, "days day Tage Tag": 8.64e7}
    | {"weeks week Wochen Woche": 6.048e8},
    "calendar": {"months month Monate Monat": 1, "years year yrs yr Jahre Jahr": 12},
    "speed": {"km/h kmh kph": 1, "mph": 1.609344, "m/s": 3.6},
    "energy": {"Wh": 1, "kWh": 1e3, "MWh": 1e6},
    "food": {"kJ": 1, "kcal": 4.184},
    "power": {"W": 1, "kW": 1e3, "MW": 1e6},
    "data": {"B": 1, "bytes byte Byte Bytes": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12},
}
# None of these can be converted into another one.
_OTHERS = ("°C", "°F", "%", "pcs pc piece pieces", "Stück Stk", "items item", "units unit")
_COUNTS = ("people person persons", "points point pts", "pages page")
_CURRENCIES = (
    *("€ EUR EURO EUROS", "$ USD US$", "₹ INR RS", "£ GBP", "CHF FR SFR", "¥", "JPY 円", "KR"),
    *("CNY 元 RMB", "CZK KČ", "PLN ZŁ", "BRL R$", "AUD A$ AU$", "CAD C$ CA$", "NZD NZ$", "HKD HK$"),
    *("SGD S$", "MXN MX$", "MYR RM", "IDR RP", "RON LEI"),
)
# Some of these are words too, so they only count in capitals.
_CODES = frozenset(
    {"SEK", "NOK", "DKK", "ISK", "HUF", "BGN", "TRY", "RUB", "UAH", "ILS", "AED"}
    | {"SAR", "QAR", "KWD", "EGP", "ZAR", "NGN", "KES", "GHS", "MAD", "ARS", "CLP"}
    | {"COP", "PEN", "KRW", "TWD", "THB", "PHP", "VND", "PKR", "BDT", "LKR", "NPR"}
    | {"AUD", "CAD", "NZD", "HKD", "SGD", "MXN", "MYR", "IDR", "RON", "BRL", "PLN"}
    | {"CZK"}
)
_NEEDS_ITS_CASE = frozenset({"mg", "ms", "mw"})  # An M is a million, and an m a thousandth.
_LONGEST_IN_ANY_CASE = 3


def _list_units() -> dict[str, Unit]:
    units = {}
    for kind, names in _MEASURES.items():
        for spellings, size in names.items():
            unit = Unit(spellings.split()[0], kind, size)
            units.update(dict.fromkeys(spellings.split(), unit))
    for spellings in (*_OTHERS, *_COUNTS):
        name = spellings.split()[0]
        units.update(dict.fromkeys(spellings.split(), Unit(name, name)))
    return units


_UNITS = _list_units()
_IN_ANY_CASE = {
    name.lower(): unit for name, unit in _UNITS.items() if name.lower() not in _NEEDS_ITS_CASE
}
_MONEY = {
    spelling: Unit(name, name, is_money=True)
    for name, *others in map(str.split, _CURRENCIES)
    for spelling in (name, *others)
}


@lru_cache(maxsize=1_000)
def find_currency(text: str) -> Unit | None:
    """Return the currency that a text names, such as ``€``, ``EUR``, and ``Rs``."""
    if text.upper() in _CODES and not text.isupper():
        return None
    if text.upper() in _MONEY:
        return _MONEY[text.upper()]
    if text in _CODES:
        return Unit(text, text, is_money=True)
    is_sign = len(text) == 1 and unicodedata.category(text) == "Sc"
    return Unit(text, text, is_money=True) if is_sign else None


@lru_cache(maxsize=1_000)
def find_unit(text: str) -> Unit | None:
    """Return the unit or the currency that a text names, or None if it isn't a known one."""
    if text in _UNITS:
        return _UNITS[text]
    # KG and Kg are kg, but "48 Hours" is a title.
    is_plain = len(text) > 1 and (len(text) <= _LONGEST_IN_ANY_CASE or text.isupper())
    folded = _IN_ANY_CASE.get(text.lower()) if is_plain else None
    return folded or find_currency(text)
